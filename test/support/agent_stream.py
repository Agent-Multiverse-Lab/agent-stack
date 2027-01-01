"""真实 API 冒烟测试和离线协议测试共用的 HTTP/SSE 客户端。"""

import json
from urllib.parse import quote, urlencode
from uuid import uuid4

import httpx
from httpx_sse import connect_sse

DEFAULT_AGENT_ID = "LeaderAgent"
DEFAULT_QUERY = "请使用网络搜索找出黑泽明剧本的特点，并原样引用至少一个搜索结果的完整 URL。"


COLLABORATION_QUERY = """请实际调用协作工具完成测试，按顺序逐步执行，避免搜索和文件操作。
1. 用 list_agents 找到通用对话 Agent，优先选 LeaderAgent。只用一次 spawn_agent，给它的任务是
“这是独立回复测试，不调用任何工具，不继续委派，只回复 ALPHA-SUCCESS”。
2. 用 wait_for_turns 等待结束，再用 get_turn 核对第一轮结果。
3. 用 send_task 向同一 thread_id 追加任务“不要调用任何工具，只回复 BETA-SUCCESS”。
4. 用 wait_for_turns 等第二轮结束，最后报告两轮结果。"""


def _check_collaboration(messages: list[dict], thread_id: str, run_id: str, *, successors: tuple[str, ...] = ()) -> None:
    """核对服务端记录的调用和回执，避免只凭模型的最终文本判断通过。"""
    calls = [
        call for message in messages if (message.get("run") or {}).get("run_id") in (run_id, *successors)
        for call in message["tool_calls"]
    ]
    # 协作等待会挂起当前段。只允许同一工具调用在后续段实际完成时替代该挂起记录。
    resumed = {call.get("tool_call_id") for call in calls if call["name"] == "wait_for_turns" and call["status"] == "completed"}
    calls = [call for call in calls if not (
        successors and call["name"] == "wait_for_turns" and call["status"] == "interrupted"
        and call.get("tool_call_id") and call["tool_call_id"] in resumed
    )]
    names = [call["name"] for call in calls]
    for name in ("list_agents", "spawn_agent", "get_turn", "send_task", "wait_for_turns"):
        if name not in names:
            raise AssertionError(f"缺少 {name}，实际调用为 {names}")
    if any(call["status"] != "completed" for call in calls):
        raise AssertionError("存在未成功的工具调用")
    if names.count("spawn_agent") != 1 or names.count("send_task") != 1:
        raise AssertionError("应创建一个协作会话并追加一次任务")

    def outputs(name: str) -> list:
        return [json.loads(call["output"]["content"]) for call in calls if call["name"] == name]

    first, second = outputs("spawn_agent")[0], outputs("send_task")[0]
    if not first["thread_id"] or first["thread_id"] == thread_id or second["thread_id"] != first["thread_id"]:
        raise AssertionError("两轮任务必须复用同一个独立会话")
    if first["turn_id"] == second["turn_id"] or first["run_id"] == second["run_id"]:
        raise AssertionError("追加任务必须新建 Turn 和 Run")
    if not any(item["turn_id"] == first["turn_id"] and item["status"] == "completed" for item in outputs("get_turn")):
        raise AssertionError("未查到第一轮完成记录")
    waited = {item["turn_id"]: item for group in outputs("wait_for_turns") for item in group}
    for receipt, expected in ((first, "ALPHA-SUCCESS"), (second, "BETA-SUCCESS")):
        result = waited.get(receipt["turn_id"], {})
        if (
            result.get("status") != "completed" or result.get("thread_id") != first["thread_id"]
            or result.get("run_id") != receipt["run_id"] or expected not in (result.get("result") or "")
        ):
            raise AssertionError(f"等待结果未确认 {expected}")


def _wait_for_event(client: httpx.Client, path: str, event_name: str) -> dict:
    if not isinstance(path, str) or not path.startswith("/api/v1/agents/sessions/"):
        raise AssertionError(f"响应缺少有效的运行事件路径：{path!r}")
    with connect_sse(client, "GET", path) as source:
        source.response.raise_for_status()
        for event in source.iter_sse():
            if event_name == "agent.session.turn.completed" and event.event == "agent.session.turn.yielded":
                payload = json.loads(event.data)
                assert payload.get("status") == "yielded", payload
                return payload
            if event.event == event_name:
                return json.loads(event.data)
            if event.event in {
                "error", "cancelled", "rejected", "failed",
                "agent.session.turn.failed", "agent.session.turn.cancelled", "agent.session.turn.interrupted",
                "agent.session.turn.completed", "agent.session.turn.yielded",
            }:
                raise AssertionError(f"等待 {event_name} 时收到 {event.event} 事件")
    raise AssertionError(f"事件流在 {event_name} 之前关闭")


def run_smoke(
    client: httpx.Client, agent_id: str, model_spec: str, query: str, *, collaboration: bool = False,
) -> str:
    thread = client.post(
        "/api/v1/agents/sessions", headers={"Idempotency-Key": str(uuid4())},
        json={"agent_id": agent_id, "config_snapshot": {"model_spec": model_spec}},
    ).raise_for_status().json()
    return send_turn(client, thread["thread_id"], query, collaboration=collaboration)


def send_turn(client: httpx.Client, thread_id: str, query: str, *, collaboration: bool = False) -> str:
    run = client.post(
        f"/api/v1/agents/sessions/{thread_id}/events", headers={"Idempotency-Key": str(uuid4())},
        json={"events": [{"type": "agent.session.input.message", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": query}]},
        ]}]},
    ).raise_for_status().json()

    return follow_run(client, thread_id, run, collaboration=collaboration)


def follow_run(client: httpx.Client, thread_id: str, run: dict, *, collaboration: bool = False) -> str:
    if run.get("request_events_url"):
        run = _wait_for_event(client, run["request_events_url"], "run_created")
    if not run.get("run_id"):
        raise AssertionError(f"运行未成功派发：{run.get('status')}")

    segments = [run["run_id"]]
    path = run["stream_url"]
    while True:
        end = _wait_for_event(client, path, "agent.session.turn.completed")
        assert end["run_id"] == segments[-1] and end["thread_id"] == thread_id, end
        if end["status"] == "completed":
            break
        successor = end.get("next_run_id")
        if not isinstance(successor, str) or not successor or successor in segments or len(segments) >= 32:
            raise AssertionError("执行段切换缺少有效的新 Run")
        segments.append(successor)
        path = f"/api/v1/agents/sessions/{quote(thread_id, safe='')}/events?{urlencode({'run_id': successor})}"
    if collaboration:
        detail = client.get(f"/api/v1/agents/sessions/{thread_id}").raise_for_status().json()
        _check_collaboration(detail["messages"], thread_id, run["run_id"], successors=tuple(segments[1:]))
    return segments[-1]
