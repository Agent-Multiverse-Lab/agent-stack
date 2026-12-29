"""Earth-Bench 诊断只保存可复核的工具字段。禁止把原始事件、异常文本或模型消息写入报告。"""

import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

BAND = r"/workspace/Geneva-Lake_sur_refl_b0[12]_2022-08-\d{2}\.tif"
ARTIFACT = r"/workspace/outputs/vision/[0-9a-f]{32}/(?:report\.json|image-\d+\.(?:tiff?|png|jpeg))"
EVENTS = {
    "agent.session.turn.tool_call.added": "requested",
    "agent.session.turn.tool.started": "started",
    "agent.session.turn.tool.finished": "finished",
    "agent.session.turn.tool.result": "result",
    "agent.session.turn.tool.error": "error",
}
REDACTED = "[redacted]"


class Divergence(AssertionError):
    """首次可验证的偏差。只接收经过筛选的实际值。"""

    def __init__(self, category, field, expected, actual, *, step=None, call_id=None, date=None):
        self.detail = {"category": category, "field": field, "expected": expected, "actual": actual}
        for key, value in (("step", step), ("tool_call_id", call_id), ("date", date)):
            if value is not None:
                self.detail[key] = value
        super().__init__(json.dumps(self.detail, ensure_ascii=False))


def safe_path(value):
    if isinstance(value, str) and re.fullmatch(f"{BAND}|{ARTIFACT}", value):
        return value
    return REDACTED


def number(value):
    if type(value) is int and abs(value) <= 2**53:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    return None


def _dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def _name(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,160}", value) and not value.startswith(("sk-", "eyJ")):
        return value
    return REDACTED


def request(name, raw):
    args = _dict(raw)
    files = _dict(args.get("files"))
    params = _dict(args.get("arguments"))
    safe = {}
    if "profile" in params:
        profile = params["profile"]
        safe["profile"] = profile if profile in ("standard", "earth_bench_v2") else REDACTED
    if "threshold" in params:
        safe["threshold"] = number(params["threshold"])
    return {
        "name": _name(name),
        "tool": _name(args.get("tool_name")),
        "files": {k: safe_path(files[k]) for k in ("nir", "red", "image") if k in files},
        "arguments": safe,
        "other_fields": (len(set(args) - {"tool_name", "files", "arguments"})
                         + len(files.keys() - {"nir", "red", "image"}) + len(params.keys() - safe.keys())),
    }


def response(output):
    obj = _dict(output)
    record = _dict(obj.get("content", obj))
    values = _dict(record.get("result"))
    images = record.get("images")
    return {
        "report_path": safe_path(record.get("report_path")) if record.get("report_path") else None,
        "images": [safe_path(p) for p in images] if isinstance(images, list) else [],
        "result": {k: number(values[k]) for k in ("mean", "fraction_above", "valid_pixels", "count") if k in values},
    }


def error_kind(error):
    """分类时可使用原错误，日志中只保留固定类别。"""
    text = str(error).lower()
    for category, words in (
        ("timeout", ("timeout", "timed out", "超时")),
        ("permission", ("denied", "permission", "权限", "审批", "拒绝")),
        ("input_file", ("file not found", "no such file", "文件不存在")),
        ("invalid_input", ("validation", "invalid", "参数", "格式")),
        ("connection", ("connect", "连接")),
    ):
        if any(word in text for word in words):
            return category
    return "tool_error"


class ToolTrace:
    def __init__(self, report: Path, result: dict):
        self.result = result
        self.path = report.with_suffix(report.suffix + ".events.jsonl")
        result["events_file"] = self.path.name
        result["started_at"] = datetime.now(UTC).isoformat()

    def write(self, stage, event, **fields):
        row = {"at": datetime.now(UTC).isoformat(), "event": event, "case": self.result["case"],
               "attempt": self.result["attempt"], "thread_id": self.result.get("thread_id"),
               **{k: stage[k] for k in ("stage", "input_id", "run_id", "turn_id") if k in stage}, **fields}
        with self.path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")

    def observe(self, stage, event, payload, elapsed):
        kind = EVENTS[event]
        call_id = _name(payload.get("tool_call_id"))
        calls = stage.setdefault("calls", [])
        call = next((c for c in calls if c["tool_call_id"] == call_id), None)
        if call is None:
            call = {"tool_call_id": call_id, "events": []}
            calls.append(call)
        fields = {}
        if kind in {"started", "requested"}:
            fields = request(payload.get("tool_name") or payload.get("name"), payload.get("input", payload.get("args")))
            if kind == "started" and "name" in call:
                call["changed_fields"] = [k for k in fields if call.get(k) != fields[k]]
        elif kind == "error" or _dict(payload.get("output")).get("status") == "error":
            fields["error_kind"] = error_kind(payload.get("message") or payload.get("output"))
        else:
            fields = response(payload.get("output"))
        call.update(fields, status=kind)
        call["events"].append({"event": kind, "offset_ms": elapsed})
        self.write(stage, kind, tool_call_id=call_id, offset_ms=elapsed, **fields)

    def reconcile(self, stage, messages):
        """分页从新到旧。按服务端消息顺序归并，保留只有 SSE 记录的未落库调用。"""
        streamed = {c["tool_call_id"]: c for c in stage.get("calls", [])}
        audited, raw = [], []
        for msg in sorted(messages, key=lambda m: (m.get("sequence") or 0, m["message_id"])):
            for item in msg["tool_calls"]:
                call_id = _name(item["tool_call_id"])
                live = streamed.pop(call_id, {})
                details = {key: msg.get(key) for key in ("message_id", "sequence", "started_at", "finished_at", "duration_ms")}
                rec = {"tool_call_id": call_id, "events": live.get("events", []), "status": _name(item["status"]),
                       **details, **request(item["name"], item.get("args")), **response(item.get("output"))}
                changed = set(live.get("changed_fields", []))
                changed.update(k for k in ("name", "tool", "files", "arguments", "other_fields",
                                           "report_path", "images", "result") if k in live and live[k] != rec[k])
                if changed:
                    rec["changed_fields"] = sorted(changed)
                if "error_kind" in live:
                    rec["error_kind"] = live["error_kind"]
                if item.get("error") or item["status"] == "error":
                    rec["error_kind"] = error_kind(item.get("error") or item.get("output"))
                audited.append(rec)
                raw.append(item)
                self.write(stage, "audit", step=len(raw), **rec)
        stage["calls"] = audited + list(streamed.values())
        stage["tool_calls"] = len(audited)
        stage["tool_ms"] = [c["duration_ms"] for c in audited if c["duration_ms"] is not None]
        return raw
