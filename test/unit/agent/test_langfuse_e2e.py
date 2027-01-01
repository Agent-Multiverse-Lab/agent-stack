"""用独立 HTTP 响应核对审批恢复和取消场景的追踪归属。"""

import json

import httpx
import pytest

from test.support import langfuse

TURN = {
    "thread_id": "session",
    "created_at": "2026-12-29T12:00:00Z",
    "completed_at": "2026-12-30T12:00:00Z",
    "runs": [{"run_id": "first", "run_type": "chat"}, {"run_id": "second", "run_type": "resume"}],
}


def _tree(run_id, kind):
    root = {
        "id": "root", "traceId": f"trace-{run_id}", "sessionId": "session",
        "metadata": {"s2c_run_id": run_id, "run_type": kind}, "endTime": TURN["completed_at"],
    }
    child = {**root, "id": "child", "parentObservationId": "root", "sessionId": None}
    return root, child


@pytest.fixture
def project(monkeypatch):
    monkeypatch.setenv("TEST_LANGFUSE_BASE_URL", "https://traces.example.com")
    monkeypatch.setenv("TEST_LANGFUSE_PUBLIC_KEY", "test-public")
    monkeypatch.setenv("TEST_LANGFUSE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(langfuse, "sleep", lambda _: None)


def test_no_test_project_never_uses_application_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "business-public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "business-secret")
    monkeypatch.setattr(httpx, "Client", lambda **kw: pytest.fail("没有测试凭据时不应查询"))
    assert langfuse.langfuse_settings() == {}
    langfuse.check_turn_traces(TURN, "first", "second")


@pytest.mark.parametrize("name,value", [
    ("TEST_LANGFUSE_SECRET_KEY", " "), ("TEST_LANGFUSE_PUBLIC_KEY", ""),
    ("TEST_LANGFUSE_BASE_URL", "http://traces.example.com"),
    ("TEST_LANGFUSE_BASE_URL", "https://user:embedded@traces.example.com"),
])
def test_incomplete_or_unsafe_project_fails_without_echoing_credentials(project, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name) as error:
        langfuse.langfuse_settings()
    assert "embedded" not in str(error.value) and "test-secret" not in str(error.value)


def test_readback_follows_cursor_and_only_retries_missing_runs(project, monkeypatch):
    requests = []

    def respond(request):
        assert request.method == "GET" and request.url.path == "/api/public/v2/observations"
        assert request.url.host == "traces.example.com" and request.headers["Authorization"].startswith("Basic ")
        query = request.url.params
        assert query["fields"] == "core,basic,metadata"
        assert query["fromStartTime"] == TURN["created_at"] and query["toStartTime"] == TURN["completed_at"]
        condition, = json.loads(query["filter"])
        assert condition["column"] == "metadata" and condition["key"] == "s2c_run_id"
        run_id = condition["value"]
        requests.append(run_id)
        if run_id == "first":
            root, child = _tree("first", "chat")
            if "cursor" not in query:
                return httpx.Response(200, json={"data": [child], "meta": {"cursor": "next"}})
            assert query["cursor"] == "next"
            return httpx.Response(200, json={"data": [root], "meta": {}})
        rows = [] if requests.count("second") == 1 else _tree("second", "resume")
        return httpx.Response(200, json={"data": rows, "meta": {}})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(respond), **kw))
    langfuse.check_turn_traces(TURN, "first", "second")
    assert requests == ["first", "first", "second", "second"]


@pytest.mark.parametrize("root_change,child_change", [
    ({"sessionId": "other"}, {}), ({"endTime": None}, {}), ({}, {"endTime": None}),
    ({}, {"parentObservationId": "unrelated"}), ({}, {"traceId": "unrelated"}),
    ({}, {"metadata": {"s2c_run_id": "first", "run_type": "resume"}}),
    ({"metadata": {"s2c_run_id": "second", "run_type": "chat"}}, {}),
])
def test_unrelated_or_unfinished_observations_do_not_count(root_change, child_change):
    root, child = _tree("second", "resume")
    assert not langfuse._has_run_tree([root | root_change, child | child_change], "session", "second", "resume")


def test_missing_resume_fails_even_if_chat_was_exported(project, monkeypatch):
    monkeypatch.setattr(langfuse, "_observations", lambda *_: _tree("first", "chat"))
    with pytest.raises(AssertionError, match="second"):
        langfuse.check_turn_traces(TURN, "first", "second")


def test_cancel_checks_the_interrupted_model_run_only(project, monkeypatch):
    def observations(client, turn, run_id):
        assert run_id == "first"
        return _tree(run_id, "chat")

    monkeypatch.setattr(langfuse, "_observations", observations)
    langfuse.check_turn_traces({**TURN, "runs": TURN["runs"][:1], "status": "cancelled"}, "first")


def test_auth_error_omits_response_body(project, monkeypatch):
    monkeypatch.setattr(httpx.Client, "get", lambda *_args, **_kw: httpx.Response(401, text="sensitive-body"))
    with pytest.raises(AssertionError, match="401") as error:
        langfuse.check_turn_traces(TURN, "first", "second")
    assert "sensitive-body" not in str(error.value)
