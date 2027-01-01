"""从用户登录到会话检索、权限校验和归档。"""

from uuid import uuid4

import httpx

from test.e2e.api.sessions import SESSIONS, create_session, event, login, message
from test.support.agent_stream import DEFAULT_AGENT_ID


def test_login_resolves_registered_identity_and_requires_bearer(api_url):
    with httpx.Client(base_url=api_url, trust_env=False) as user:
        account = login(user)
        assert user.get("/api/auth/me").raise_for_status().json() == account
        assert not account["is_admin"]
        del user.headers["Authorization"]
        missing = user.get(SESSIONS)
        assert missing.status_code == 401 and missing.json()["detail"] == "Authentication credentials were not provided."


def test_rejected_login_and_validation_do_not_leak_credentials(api_url):
    with httpx.Client(base_url=api_url, trust_env=False) as user:
        credentials = {"email": f"{uuid4().hex}@example.com", "password": uuid4().hex}
        user.post("/api/auth/register", json=credentials).raise_for_status()
        duplicate = user.post("/api/auth/register", json=credentials)
        assert duplicate.status_code == 409 and duplicate.json()["detail"] == "Email already exists."
        bad = {**credentials, "password": uuid4().hex}
        denied = user.post("/api/auth/login", json=bad)
        assert denied.status_code == 401 and denied.json()["detail"] == "Invalid email or password."
        assert bad["password"] not in denied.text and "access_token" not in denied.json()
        invalid = user.post("/api/auth/login", json={**credentials, "email": "invalid"})
        assert invalid.status_code == 422 and invalid.json()["detail"] == "Invalid authentication request."
        assert credentials["password"] not in invalid.text and "access_token" not in invalid.json()
        assert user.get("/api/auth/me").status_code == 401
        assert user.post("/api/auth/login", json=credentials).raise_for_status().json()["access_token"]


def test_create_retries_are_scoped_to_user_and_intent(client, other):
    headers = {"Idempotency-Key": str(uuid4())}
    data = {"title": uuid4().hex, "agent_id": DEFAULT_AGENT_ID}
    first = client.post(SESSIONS, json=data, headers=headers).raise_for_status().json()
    retry = client.post(SESSIONS, json=data, headers=headers).raise_for_status().json()
    assert first["thread_id"] == retry["thread_id"]
    conflict = client.post(SESSIONS, json={**data, "title": "另一个会话"}, headers=headers)
    assert conflict.status_code == 409 and conflict.json()["detail"] == "Idempotency-Key 已用于其他输入或控制操作"
    saved = client.get(f"{SESSIONS}/{first['thread_id']}").raise_for_status().json()
    assert saved["thread"]["title"] == data["title"]
    independent = other.post(SESSIONS, json=data, headers=headers).raise_for_status().json()
    assert independent["thread_id"] != first["thread_id"]
    assert independent["uid"] != first["uid"]


def test_rename_pin_search_then_archive(client):
    thread = create_session(client)
    path = f"{SESSIONS}/{thread}"
    title = "回归验证 " + uuid4().hex
    client.post(path, json={"title": title, "pinned": True}).raise_for_status()
    matches = client.get(f"{SESSIONS}/search", params={"q": title, "is_pinned": True}).raise_for_status().json()
    assert [(item["thread_id"], item["title"]) for item in matches["items"]] == [(thread, title)]
    assert client.get(path).raise_for_status().json()["thread"]["pinned"] is True
    assert client.post(path + "/archive").status_code == 204
    assert client.get(path).status_code == 404
    assert not client.get(f"{SESSIONS}/search", params={"q": title}).raise_for_status().json()["items"]


def test_search_cursor_does_not_repeat_or_lose_sessions(client):
    title = uuid4().hex
    expected = {create_session(client, title=title + str(i)) for i in range(3)}
    params = {"q": title, "limit": 2}
    first = client.get(f"{SESSIONS}/search", params=params).raise_for_status().json()
    assert first["next_cursor"] and len(first["items"]) == 2
    second = client.get(
        f"{SESSIONS}/search", params={**params, "after": first["next_cursor"]},
    ).raise_for_status().json()
    assert second["next_cursor"] is None and len(second["items"]) == 1
    assert {item["thread_id"] for item in first["items"] + second["items"]} == expected


def test_another_user_cannot_discover_change_or_submit(client, other):
    title = uuid4().hex
    thread = create_session(client, title=title)
    path = f"{SESSIONS}/{thread}"
    assert not other.get(f"{SESSIONS}/search", params={"q": title}).raise_for_status().json()["items"]
    denied = other.get(path)
    missing = other.get(f"{SESSIONS}/{uuid4()}")
    assert denied.status_code == missing.status_code == 404
    assert denied.json()["detail"] == missing.json()["detail"]
    assert other.post(path, json={"title": "改名"}).status_code == 404
    assert event(other, thread, message("添加消息")).status_code == 404
    assert other.post(path + "/archive").status_code == 404
    detail = client.get(path).raise_for_status().json()
    assert detail["thread"]["title"] == title
    assert not detail["messages"]
