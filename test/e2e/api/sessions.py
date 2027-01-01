"""通过公开接口准备账号和会话，保留原始响应供调用方检查。"""

import secrets
import time
from uuid import uuid4

from test.support.agent_stream import DEFAULT_AGENT_ID

SESSIONS = "/api/v1/agents/sessions"


def login(client, email=None):
    credentials = {"email": email or f"{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
    registered = client.post("/api/auth/register", json=credentials).raise_for_status().json()
    auth = client.post("/api/auth/login", json=credentials).raise_for_status().json()
    assert auth["user"]["uid"] == registered["uid"]
    client.headers["Authorization"] = f"Bearer {auth['access_token']}"
    return registered


def configure_chat(admin, *, enabled):
    path = "/api/models/providers/deepseek"
    preset = admin.get(path).raise_for_status().json()["data"]
    admin.put(path, json={
        "base_url": preset["base_url"], "models": preset["models"], "is_enabled": enabled,
    }).raise_for_status()
    model = next(item for item in preset["models"] if item["category"] == "chat")
    return f"{preset['provider_id']}:{model['model_id']}"


def configure_replay(admin, url):
    admin.post("/api/models/providers", json={
        "provider_id": "replay", "name": "Local replay", "protocol": "openai_compatible",
        "base_url": url, "api_key": "offline-only", "is_enabled": True,
        "models": [{"model_id": "chat", "category": "chat"}],
    }).raise_for_status()
    return "replay:chat"


def create_session(client, *, agent_id=DEFAULT_AGENT_ID, **fields):
    response = client.post(
        SESSIONS, headers={"Idempotency-Key": str(uuid4())}, json={"agent_id": agent_id, **fields},
    )
    return response.raise_for_status().json()["thread_id"]


def event(client, session, data, *, key=None):
    return client.post(
        f"{SESSIONS}/{session}/events",
        headers={"Idempotency-Key": key or str(uuid4())}, json={"events": [data]},
    )


def resume_after_cleanup(client, session, resume, *, key=None):
    """中断事件可能先于沙箱回收，沿用同一幂等键重试这一次回答。"""
    key = key or str(uuid4())
    while True:
        response = event(client, session, resume, key=key)
        if response.status_code != 409 or response.json().get("detail") != "仍在清理上一执行段，请稍后重试":
            return response.raise_for_status().json()
        time.sleep(0.5)


def message(text, **options):
    return {
        "type": "agent.session.input.message",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": text}]}],
        "options": options,
    }
