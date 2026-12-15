"""真实 API 冒烟测试和离线协议测试共用的 HTTP/SSE 客户端。"""

import json

import httpx
from httpx_sse import connect_sse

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


def run_smoke(client: httpx.Client, agent_id: str, model_spec: str, query: str) -> str:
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
