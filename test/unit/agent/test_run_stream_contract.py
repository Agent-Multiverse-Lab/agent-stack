"""用模拟的 HTTP 响应验证 SSE 客户端的请求与事件顺序。"""

import json

import httpx

from test.e2e.api import sessions
from test.support.agent_stream import DEFAULT_AGENT_ID, DEFAULT_QUERY, _check_collaboration, run_smoke


def test_run_stream_contract() -> None:
    """离线复核立即派发和等待区派发都跟随服务返回的事件 URL。"""
    run = {"run_id": "r1", "stream_url": "/api/v1/agents/sessions/t1/events?run_id=r1"}
    queued = {"request_events_url": "/api/v1/agents/sessions/t1/events?input_id=q1", "status": "queued"}

    for accepted in (run, queued):
        responses = [
            httpx.Response(200, json={"thread_id": "t1"}),
            httpx.Response(202, json=accepted),
        ]
        expected_paths = ["/api/v1/agents/sessions", "/api/v1/agents/sessions/t1/events"]
        if accepted is queued:
            responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
                ': ping\n\nevent: queued\ndata: {"status":"queued"}\n\n'
                f"event: run_created\ndata: {json.dumps(run)}\n\n"
            )))
            expected_paths.append(queued["request_events_url"])
        responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
            'event: agent.session.turn.completed\ndata: {"type":"agent.session.turn.completed","run_id":"r1","thread_id":"t1","status":"completed"}\n\n'
        )))
        expected_paths.append(run["stream_url"])

        requests = []

        def respond(request):
            requests.append(request)
            return responses.pop(0)

        with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
            assert run_smoke(client, DEFAULT_AGENT_ID, "test:model", DEFAULT_QUERY) == "r1"
        assert [request.url.raw_path.decode() for request in requests] == expected_paths
        assert [request.method for request in requests[:2]] == ["POST", "POST"]
        assert all(request.method == "GET" for request in requests[2:])
        assert json.loads(requests[0].content) == {"agent_id": DEFAULT_AGENT_ID, "config_snapshot": {"model_spec": "test:model"}}
        assert all("Idempotency-Key" in r.headers for r in requests[:2])
        assert json.loads(requests[1].content) == {"events": [{"type": "agent.session.input.message", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": DEFAULT_QUERY}]},
        ]}]}


def test_resume_retries_only_pending_cleanup_with_the_original_receipt(monkeypatch):
    import pytest

    monkeypatch.setattr(sessions.time, "sleep", lambda _: None)
    replies = [
        httpx.Response(409, json={"detail": "仍在清理上一执行段，请稍后重试"}),
        httpx.Response(202, json={"run_id": "resume"}),
        httpx.Response(409, json={"detail": "等待点已变化"}),
    ]
    requests = []

    def respond(request):
        requests.append(request)
        return replies.pop(0)

    answer = {"type": "agent.session.input.resume", "waitpoint_id": "approval"}
    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
        assert sessions.resume_after_cleanup(client, "thread", answer, key="original") == {"run_id": "resume"}
        assert [r.headers["Idempotency-Key"] for r in requests] == ["original", "original"]
        assert requests[0].content == requests[1].content
        with pytest.raises(httpx.HTTPStatusError, match="409"):
            sessions.resume_after_cleanup(client, "thread", answer)


def test_run_stream_follows_the_successor_and_rejects_cycles() -> None:
    import pytest

    for successor in ("r2", "r1"):
        def respond(request):
            if request.method == "POST":
                return httpx.Response(200, json={
                    "thread_id": "session", "run_id": "r1", "stream_url": "/api/v1/agents/sessions/session/events?run_id=r1",
                })
            rid = request.url.params["run_id"]
            assert rid in ("r1", "r2")
            status = "yielded" if rid == "r1" else "completed"
            data = dict(run_id=rid, thread_id="session", status=status, next_run_id=successor)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=f"event: agent.session.turn.{status}\ndata: {json.dumps(data)}\n\n")

        with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
            if successor == "r1":
                with pytest.raises(AssertionError, match="新 Run"):
                    run_smoke(client, DEFAULT_AGENT_ID, "test:model", DEFAULT_QUERY)
            else:
                assert run_smoke(client, DEFAULT_AGENT_ID, "test:model", DEFAULT_QUERY) == "r2"


def test_collaboration_requires_two_independent_turns() -> None:
    """离线校验验收条件，拒绝未调用工具、误复用轮次或等待结果缺失。"""
    import pytest

    first = {"thread_id": "peer", "turn_id": "t1", "run_id": "r1"}
    second = {"thread_id": "peer", "turn_id": "t2", "run_id": "r2"}
    first_result = {**first, "status": "completed", "result": "ALPHA-SUCCESS"}
    second_result = {**second, "status": "completed", "result": "BETA-SUCCESS"}

    def check(receipt: dict, result: dict) -> None:
        events = [
            ("list_agents", []), ("spawn_agent", first), ("wait_for_turns", [first_result]),
            ("get_turn", first_result), ("send_task", receipt), ("wait_for_turns", [result]),
        ]
        calls = [
            {"name": name, "status": "completed", "output": {"content": json.dumps(value)}}
            for name, value in events
        ]
        _check_collaboration([{"run": {"run_id": "r0"}, "tool_calls": calls}], "root", "r0")

    check(second, second_result)
    with pytest.raises(AssertionError, match="缺少 list_agents"):
        _check_collaboration([], "root", "r0")
    with pytest.raises(AssertionError, match="独立会话"):
        check({**second, "thread_id": "other"}, second_result)
    with pytest.raises(AssertionError, match="新建 Turn"):
        check(first, first_result)
    with pytest.raises(AssertionError, match="BETA-SUCCESS"):
        check(second, {**second_result, "status": "failed"})
