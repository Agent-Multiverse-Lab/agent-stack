"""Agent Eval 的工具事件与持久历史对账。只留执行证据，不留模型消息和识别结果。"""

import json
import re
from datetime import UTC, datetime

from test.support.earth_trace import EVENTS, error_kind


def ident(value):
    if (
        isinstance(value, str)
        and re.fullmatch(r"[\w.:-]{1,180}", value)
        and not value.startswith(("sk-", "eyJ"))
    ):
        return value
    return None


def outcome(value, depth=0):
    """MCP 回包可嵌在工具消息、JSON 字符串或文本块中。仅提取回执与错误类别。"""
    if depth > 6:
        return None, None
    if isinstance(value, str):
        if len(value) > 131072:
            return None, None
        try:
            return outcome(json.loads(value), depth + 1)
        except (ValueError, RecursionError):
            return None, None
    trace_id = error = None
    if isinstance(value, dict):
        token = value.get("trace_id")
        if isinstance(token, str) and re.fullmatch("[0-9a-f]{32}", token):
            trace_id = token
        if (
            value.get("status") in ("failed", "error", "cancelled", "interrupted")
            or value.get("ok") is False
            or value.get("isError") is True
            or value.get("error")
        ):
            error = error_kind(value.get("error") or value.get("message") or value.get("content"))
        nested = [value[k] for k in ("content", "text", "structuredContent", "result") if k in value]
    elif isinstance(value, list):
        nested = value[:8]
    else:
        return None, None
    for item in nested:
        token, kind = outcome(item, depth + 1)
        trace_id = trace_id or token
        error = error or kind
    return trace_id, error


class Audit:
    def __init__(self, folder, prefix="", inputs=()):
        self.folder = folder
        self.prefix = prefix + "_" if prefix else ""
        self.inputs = set(inputs)
        self.calls = {}
        self.streamed = {}

    def write(self, stage, event, **fields):
        row = {
            "at": datetime.now(UTC).isoformat(),
            "event": event,
            **{k: stage[k] for k in ("run_id", "input_id", "turn_id") if k in stage},
            **fields,
        }
        with (self.folder / "agent.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        if event == "dispatched":
            from backend.infrastructure.observability import logger

            logger.info("agent.eval dispatched attempt=%s run_id=%s", ident(self.folder.name), ident(row.get("run_id")))

    def request(self, name, args):
        tool = ident(name)
        if self.prefix and tool and tool.startswith(self.prefix):
            tool = tool.removeprefix(self.prefix)
        info = {"tool": tool}
        if name == "call_image_mcp" and isinstance(args, dict):
            files = args.get("files")
            info["mcp_tool"] = ident(args.get("tool_name"))
            params = args.get("arguments")
            if isinstance(params, dict) and isinstance(params.get("model"), str):
                model = params["model"]
                if re.fullmatch(r"yolo[0-9]{1,2}[nslmx](?:-sem|-cls|-seg)?", model):
                    info["model"] = model
            if isinstance(files, dict):
                info["inputs"] = [
                    path for path in files.values() if isinstance(path, str) and path in self.inputs
                ]
                info["other_inputs"] = len(files) - len(info["inputs"])
        return info

    def observe(self, stage, event, payload, elapsed):
        kind = EVENTS[event]
        cid = ident(payload.get("tool_call_id"))
        trace_id, error = outcome(payload.get("output"))
        if kind == "error":
            error = error_kind(payload.get("message"))
        item = self.streamed.setdefault(cid, {"events": []})
        info = {}
        if kind in ("requested", "started"):
            info = self.request(
                payload.get("tool_name") or payload.get("name"), payload.get("input", payload.get("args"))
            )
            item["request"] = info
        if error:
            item["error_kind"] = error
        entry = {"event": kind, "offset_ms": elapsed, "trace_id": trace_id}
        item["events"].append(entry)
        self.write(
            stage,
            kind,
            tool_call_id=cid,
            offset_ms=elapsed,
            trace_id=trace_id,
            **(info or {"tool": item.get("request", {}).get("tool")}),
            error_kind=error,
        )

    def reconcile(self, stage, messages):
        raw = []
        for msg in sorted(messages, key=lambda m: (m.get("sequence") or 0, m["message_id"])):
            for c in msg["tool_calls"]:
                raw.append(c)
                cid = ident(c.get("tool_call_id"))
                live = self.streamed.pop(cid, {"events": []})
                trace_id, error = outcome(c.get("output"))
                if c.get("error"):
                    error = error_kind(c["error"])
                key = trace_id or "history-" + str(len(raw))
                if key in self.calls:
                    key = "duplicate-" + str(len(raw))
                request = self.request(c.get("name"), c.get("args"))
                item = {
                    "events": live["events"],
                    **request,
                    "tool_call_id": cid,
                    "message_id": msg["message_id"],
                    "status": ident(c.get("status")),
                    "agent_ms": msg.get("duration_ms"),
                    "error_kind": error or live.get("error_kind"),
                }
                if live.get("request") and live["request"] != request:
                    item["changed_request"] = True
                if stage.get("run_id") and item["status"] == "completed":
                    # 已完成的工具须同时有实际执行的证据。可选的请求事件来自模型。
                    events = [entry["event"] for entry in live["events"] if entry["event"] != "requested"]
                    if events != ["started", "finished"]:
                        item["incomplete_events"] = True
                self.calls[key] = item
                self.write(stage, "audit", trace_id=trace_id, **item)
        stage["tool_calls"] = len(raw)
        self.flush_unmatched()

    def flush_unmatched(self):
        # 会话失败且历史接口也不可用时，仍能看到最后一个执行中的工具。
        for cid, live in self.streamed.items():
            self.calls["sse-only-" + str(len(self.calls))] = {
                **live.get("request", {"tool": None}),
                "events": live["events"],
                "error_kind": live.get("error_kind"),
                "tool_call_id": cid,
                "status": "missing_history",
            }
        self.streamed.clear()
