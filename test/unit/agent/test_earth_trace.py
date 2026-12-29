"""可离线复现的失败归因和事件留存检查。"""

import json

import httpx
import pytest

from test.e2e.earth_bench import _check_audit, _check_step, _failure, _turn
from test.support.earth_trace import Divergence, ToolTrace, number

IMAGE = "/workspace/outputs/vision/" + "e" * 32 + "/image-1.tiff"
REPORT = "/workspace/outputs/vision/" + "d" * 32 + "/report.json"
ARGS = {"tool_name": "demo_statistics", "files": {"image": IMAGE}, "arguments": {"threshold": 0.3}}
OUT = {"content": json.dumps({"report_path": REPORT, "images": [], "result": {"fraction_above": 0.4}})}
START = "agent.session.turn.tool.started"
FINISH = "agent.session.turn.tool.finished"


def _message(seq, key, args=None, output=None, status="completed"):
    return {"message_id": seq, "sequence": seq, "role": "tool", "duration_ms": 13, "is_model_operation": False,
            "tool_calls": [{"tool_call_id": key, "name": "call_image_mcp", "args": args or ARGS,
                            "status": status, "output": output or OUT}]}


def _observe(trace, stage, key, args=None):
    trace.observe(stage, START, {"tool_call_id": key, "tool_name": "call_image_mcp", "input": args or ARGS}, 1)
    trace.observe(stage, FINISH, {"tool_call_id": key, "output": OUT}, 14)


def _trace(tmp_path):
    return ToolTrace(tmp_path / "report.json", {"case": "125", "attempt": "a", "thread_id": "s", "turns": []})


def _step(stage):
    return _check_step(stage, 0, "2022-08-02", "demo_statistics", {"image": IMAGE}, {"threshold": 0.3})


def test_reconcile_page_order_with_sse_and_detect_mismatched_history(tmp_path):
    trace, stage = _trace(tmp_path), {}
    _observe(trace, stage, "first")
    _observe(trace, stage, "second")
    calls = trace.reconcile(stage, [_message(44, "second"), _message(21, "first")])
    assert [c["tool_call_id"] for c in calls] == ["first", "second"]
    assert stage["tool_ms"] == [13, 13]
    assert _step(stage)[0]["result"] == {"fraction_above": 0.4}
    _check_audit(stage, 2)
    stage = {}
    _observe(trace, stage, "first", {**ARGS, "arguments": {"threshold": 0.31}})
    trace.reconcile(stage, [_message(21, "first")])
    with pytest.raises(Divergence) as error:
        _check_audit(stage, 1)
    assert error.value.detail["actual"] == ["arguments"]


@pytest.mark.parametrize(("change", "category"), [
    ({"arguments": {"threshold": 0.31}}, "arguments"),
    ({"tool_name": "demo_ndvi"}, "tool_order"),
    ({"files": {"image": IMAGE.replace("e" * 32, "a" * 32)}}, "artifact_link"),
    ({"extra": "unexpected"}, "arguments"),
])
def test_find_first_wrong_step(tmp_path, change, category):
    trace, stage = _trace(tmp_path), {}
    args = {**ARGS, **change}
    _observe(trace, stage, "key", args)
    trace.reconcile(stage, [_message(12, "key", args)])
    with pytest.raises(Divergence) as error:
        _step(stage)
    assert error.value.detail["category"] == category
    assert error.value.detail["tool_call_id"] == "key"
    assert error.value.detail["step"] == 1
    assert error.value.detail["date"] == "2022-08-02"


def test_missing_extra_and_incomplete_stream(tmp_path):
    trace, stage = _trace(tmp_path), {}
    trace.reconcile(stage, [])
    with pytest.raises(Divergence, match="missing_call"):
        _step(stage)
    trace.reconcile(stage, [_message(1, "a")])
    with pytest.raises(Divergence, match="extra_call"):
        _check_audit(stage, 0)
    with pytest.raises(Divergence, match="events"):
        _check_audit(stage, 1)
    _observe(trace, stage, "b")
    trace.reconcile(stage, [_message(1, "a")])
    with pytest.raises(Divergence, match="unpersisted"):
        _check_audit(stage, 1)


@pytest.mark.parametrize("history_available", [True, False])
def test_terminal_failure_retains_evidence_even_when_recovery_fails(tmp_path, history_available):
    trace = _trace(tmp_path)
    secret = "test-secret-NEVER-STORE"
    args = {**ARGS, "files": {"image": "/workspace/" + secret}, "arguments": {"threshold": 0.3, "api_key": secret}}
    prefix = "/api/v1/agents/sessions/s"
    failed = {"status": "error", "content": "permission denied " + secret}

    def api(req):
        if req.method == "POST":
            return httpx.Response(200, json={"thread_id": "s", "run_id": "r", "input_id": "i",
                                            "stream_url": prefix + "/events?cursor=1"})
        if req.url.path.endswith("/events"):
            events = [
                (START, {"tool_call_id": "k", "tool_name": "call_image_mcp", "input": args}),
                (FINISH, {"tool_call_id": "k", "output": failed}),
                ("agent.session.turn.failed", {"message": secret}),
            ]
            start = int(req.headers.get("Last-Event-ID", "0"))
            body = "".join(f"id: {i}\nevent: {name}\ndata: {json.dumps(data)}\n\n"
                           for i, (name, data) in enumerate(events, 1) if i > start)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body)
        if req.url.path.endswith("/receipt"):
            return httpx.Response(200 if history_available else 503, json={"turn_id": "t", "run_id": "r"})
        if req.url.path.endswith("/items"):
            msgs = [{"message_id": 1, "role": "user", "content": secret, "tool_calls": [], "is_model_operation": False},
                    _message(2, "k", args, failed, "error")]
            return httpx.Response(200, json={"messages": msgs, "next_before_message_id": None})
        return httpx.Response(200, json={"usage": {}, "status": "failed", "runs": []})

    with httpx.Client(transport=httpx.MockTransport(api), base_url="http://test") as client:
        with pytest.raises(AssertionError, match="运行未完成") as error:
            _turn(client, trace.result, secret, "1-1", trace)
    _failure(trace.result, trace, error.value)
    stage = trace.result["turns"][0]
    assert stage["sse_reconnect"] and stage["calls"][0]["error_kind"] == "permission"
    assert ("message_id" in stage["calls"][0]) == history_available
    assert trace.result["failure"]["category"] == "tool_error"
    assert trace.result["failure"]["tool_call_id"] == "k"
    assert secret not in trace.path.read_text() + json.dumps(trace.result)


def test_strict_numbers():
    assert number(0.3) == 0.3
    assert all(number(v) is None for v in (False, float("nan"), float("inf"), "0.3", 10**400))
