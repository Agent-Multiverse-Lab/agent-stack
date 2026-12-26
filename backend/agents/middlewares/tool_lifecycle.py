"""以整个中间件链返回的结果作为一次工具调用的结局。"""

from contextlib import contextmanager

from langchain.agents.middleware import AgentMiddleware
from langgraph.stream import ProtocolEvent

TOOL_LIFECYCLE = "s2c.tool_lifecycle"


@contextmanager
def _observe_call(request):
    """标记受管调用，避免把内部重试、校验前结果或原始异常当成最终输出。"""

    def emit(event, **fields):
        data = {"event": event, "tool_call_id": request.tool_call["id"], **fields}
        request.runtime.stream_writer({"type": TOOL_LIFECYCLE, "data": data})

    emit("tool-dispatched")
    try:
        yield emit
    except BaseException as exc:
        # 中断和取消仍由图和 Worker 处理。异常详情可能含有私有参数。
        emit("tool-error", message=type(exc).__name__)
        raise


class ToolLifecycleMiddleware(AgentMiddleware):
    """在重试、工具结果裁剪和图片校验的最外层观察最终返回值。"""

    def wrap_tool_call(self, request, handler):
        with _observe_call(request) as emit:
            result = handler(request)
            emit("tool-finished", output=result)
            return result

    async def awrap_tool_call(self, request, handler):
        with _observe_call(request) as emit:
            result = await handler(request)
            emit("tool-finished", output=result)
            return result


class ToolEventStream:
    """按图执行隔离调用，未装配中间件的图保留原生 tools 事件。"""

    def __init__(self):
        self._started: dict[tuple[tuple[str, ...], str], bool] = {}

    def consume(self, event: ProtocolEvent) -> ProtocolEvent | None:
        params = event["params"]
        data = params["data"]
        if not isinstance(data, dict):
            return event
        namespace = tuple(params.get("namespace") or ())
        if event["method"] == "custom" and data.get("type") == TOOL_LIFECYCLE:
            outcome = data.get("data")
            if not isinstance(outcome, dict) or not isinstance(outcome.get("tool_call_id"), str):
                return None
            key = namespace, outcome["tool_call_id"]
            if outcome.get("event") == "tool-dispatched":
                self._started[key] = False
                return None
            if outcome.get("event") not in ("tool-finished", "tool-error"):
                return None
            started = self._started.pop(key, None)
            if started is None:
                return None
            if not started:
                if outcome["event"] == "tool-error":
                    return None
                # 中间件直接返回，不能虚构 BaseTool 开始或耗时。
                outcome = {**outcome, "event": "tool-result"}
            return {**event, "method": "tools", "params": {**params, "data": outcome}}

        if event["method"] == "tools":
            key = namespace, data.get("tool_call_id")
            if key in self._started:
                if data["event"] in {"tool-finished", "tool-error"}:
                    return None
                if data["event"] == "tool-started":
                    if self._started[key]:
                        return None
                    self._started[key] = True
        return event
