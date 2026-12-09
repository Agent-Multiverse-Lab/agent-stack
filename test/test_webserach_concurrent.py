"""用搜索问题验证 LeaderAgent 从创建会话到运行结束的 HTTP/SSE 流程。"""

from __future__ import annotations

import argparse
import json
import os
from unittest import SkipTest

import httpx
from httpx_sse import connect_sse

DEFAULT_BASE_URL = "http://127.0.0.1:5050"
DEFAULT_AGENT_ID = "LeaderAgent"
DEFAULT_QUERY = "请使用网络搜索找出黑泽明剧本的特点，并列出来源。"


def _wait_for_event(client: httpx.Client, path: str, event_name: str) -> dict:
    if not isinstance(path, str) or not path.startswith("/api/agent/runs/"):
        raise AssertionError(f"响应缺少有效的运行事件路径：{path!r}")
    with connect_sse(client, "GET", path) as source:
        source.response.raise_for_status()
        for event in source.iter_sse():
            if event.event == event_name:
                return json.loads(event.data)
            if event.event in {"error", "cancelled", "rejected", "failed"}:
                raise AssertionError(f"收到 {event.event} 事件：{event.data}")
    raise AssertionError(f"事件流在 {event_name} 之前关闭")


def _run_smoke(client: httpx.Client, agent_id: str, model_spec: str, query: str) -> str:
    thread = client.post(
        "/api/chat/thread", json={"agent_id": agent_id, "metadata": {"model_spec": model_spec}},
    ).raise_for_status().json()
    thread_id = thread["thread_id"]
    run = client.post(
        "/api/agent/runs", json={"agent_id": agent_id, "thread_id": thread_id, "query": query},
    ).raise_for_status().json()

    if run.get("request_events_url"):
        run = _wait_for_event(client, run["request_events_url"], "run_created")
    if not run.get("run_id"):
        raise AssertionError(f"运行未成功派发：{run.get('status')}")

    end = _wait_for_event(client, run["stream_url"], "end")
    assert end["run_id"] == run["run_id"] and end["thread_id"] == thread_id, end
    assert end["status"] == "completed", end
    return run["run_id"]


def _run_live(
    base_url: str, agent_id: str, model_spec: str, query: str, token: str | None,
    email: str | None = None, password: str | None = None,
) -> str:
    with httpx.Client(base_url=base_url, timeout=120) as client:
        if not token:
            login = client.post("/api/auth/login", json={"email": email, "password": password})
            token = login.raise_for_status().json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        return _run_smoke(client, agent_id, model_spec, query)


def test_leader_agent_stream_smoke() -> None:
    token = os.getenv("AGENT_STACK_SMOKE_TOKEN")
    if not token:
        raise SkipTest("真实 Agent 冒烟测试需配置 AGENT_STACK_SMOKE_TOKEN 和 AGENT_STACK_SMOKE_MODEL_SPEC")
    model_spec = os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC")
    if not model_spec:
        raise AssertionError("请在 AGENT_STACK_SMOKE_MODEL_SPEC 中指定已启用的 provider_id:model_id")
    _run_live(os.getenv("AGENT_STACK_SMOKE_BASE_URL", DEFAULT_BASE_URL), DEFAULT_AGENT_ID, model_spec, DEFAULT_QUERY, token)


def test_run_stream_contract() -> None:
    """离线复核立即派发和等待区派发都跟随服务返回的事件 URL。"""
    run = {"run_id": "r1", "stream_url": "/api/agent/runs/r1/events?thread_id=t1"}
    queued = {"request_events_url": "/api/agent/runs/requests/q1/events", "status": "queued"}

    for accepted in (run, queued):
        responses = [
            httpx.Response(200, json={"thread_id": "t1"}),
            httpx.Response(202 if accepted is queued else 200, json=accepted),
        ]
        expected_paths = ["/api/chat/thread", "/api/agent/runs"]
        if accepted is queued:
            responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
                ': ping\n\nevent: queued\ndata: {"status":"queued"}\n\n'
                f"event: run_created\ndata: {json.dumps(run)}\n\n"
            )))
            expected_paths.append(queued["request_events_url"])
        responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
            'event: end\ndata: {"run_id":"r1","thread_id":"t1","status":"completed"}\n\n'
        )))
        expected_paths.append(run["stream_url"])

        requests = []

        def respond(request):
            requests.append(request)
            return responses.pop(0)

        with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
            assert _run_smoke(client, DEFAULT_AGENT_ID, "test:model", DEFAULT_QUERY) == "r1"
        assert [request.url.raw_path.decode() for request in requests] == expected_paths
        assert [request.method for request in requests[:2]] == ["POST", "POST"]
        assert all(request.method == "GET" for request in requests[2:])
        assert json.loads(requests[0].content) == {"agent_id": DEFAULT_AGENT_ID, "metadata": {"model_spec": "test:model"}}
        assert json.loads(requests[1].content) == {"agent_id": DEFAULT_AGENT_ID, "thread_id": "t1", "query": DEFAULT_QUERY}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("AGENT_STACK_SMOKE_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--agent-id", default=DEFAULT_AGENT_ID)
    parser.add_argument("--model-spec", default=os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC"), help="已启用的聊天模型，格式 provider_id:model_id")
    parser.add_argument("--token", default=os.getenv("AGENT_STACK_SMOKE_TOKEN"))
    parser.add_argument("--email")
    parser.add_argument("--password")
    parser.add_argument("--query", default=DEFAULT_QUERY)
    args = parser.parse_args()
    if not args.token and not (args.email and args.password):
        parser.error("请传入 --token，或同时传入 --email 和 --password。")
    if not args.model_spec:
        parser.error("请传入 --model-spec，或设置 AGENT_STACK_SMOKE_MODEL_SPEC。")
    run_id = _run_live(args.base_url, args.agent_id, args.model_spec, args.query, args.token, args.email, args.password)
    print(f"运行 {run_id} 已完成")
