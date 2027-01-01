"""Earth-Bench V2 第 125 题的长程 HTTP/SSE 测试。仅用于独立账号和隔离的测试服务。"""

import argparse
import json
import math
import os
import re
from getpass import getpass
from io import BytesIO
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
import numpy as np
from httpx_sse import connect_sse
from PIL import Image

from test.support.agent_stream import DEFAULT_AGENT_ID, _wait_for_event
from test.support.earth_trace import EVENTS, REDACTED, Divergence, ToolTrace, number

SESSIONS = "/api/v1/agents/sessions"
WORKSPACE = "/api/sandbox/workspace"


class CheckFailure(AssertionError):
    """仅使用本用例定义的固定诊断信息。"""


def check(condition, reason):
    if not condition:
        raise CheckFailure(reason)


def _band(day, band):
    return f"Geneva-Lake_sur_refl_b0{band}_2022-08-{day:02}.tif"


def _reference(data, day):
    """按 V2 定义复算，参考答案和波段数值均不放进提示词。"""
    arrays = []
    for band in (1, 2):
        with Image.open(data / _band(day, band)) as image:
            arrays.append(np.array(image, dtype=np.float32))
    red, nir = arrays
    valid = (red >= 0) & (nir >= 0) & np.isfinite(red) & np.isfinite(nir)
    result = np.full(red.shape, -9999, dtype=np.float32)
    result[valid] = (nir[valid] - red[valid]) / (nir[valid] + red[valid] + 1e-6)
    samples = result[valid]
    check(samples.size, f"第 {day} 日无有效像元")
    return result, {"date": f"2022-08-{day:02}", "mean": float(samples.mean(dtype=np.float64)),
                    "fraction": float((samples > 0.3).mean())}


def _elapsed(start):
    return round(1000 * (perf_counter() - start), 1)


def _answer(content):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
    answer = json.loads(text)
    check(isinstance(answer, dict), "答案必须为 JSON 对象")
    return answer


def _stream(client, run, stage, start, reconnect, trace):
    url = run["stream_url"]
    check(url.startswith(f"{SESSIONS}/{run['thread_id']}/events?"), "运行事件地址不属于当前会话")
    headers, seen = {}, set()
    for _ in range(2):
        # httpx-sse 会给传入的字典添加请求头。重连只认服务端游标。
        with connect_sse(client, "GET", url, headers=headers.copy()) as source:
            source.response.raise_for_status()
            for event in source.iter_sse():
                check(_elapsed(start) < 900_000, "单轮执行超过 15 分钟")
                stage.setdefault("first_event_ms", _elapsed(start))
                if event.id:
                    check(event.id not in seen, "SSE 重连后事件重复")
                    seen.add(event.id)
                if headers and not stage.get("sse_resumed"):
                    stage["sse_resumed"] = True
                    trace.write(stage, "sse_resumed", offset_ms=_elapsed(start))
                if event.event in EVENTS:
                    trace.observe(stage, event.event, json.loads(event.data), _elapsed(start))
                if event.event == "agent.session.turn.tool.started":
                    stage.setdefault("first_tool_ms", _elapsed(start))
                    if reconnect and "Last-Event-ID" not in headers:
                        check(event.id, "工具事件缺少恢复游标")
                        headers["Last-Event-ID"] = event.id
                        stage["sse_reconnect"] = True
                        trace.write(stage, "sse_reconnect", offset_ms=_elapsed(start))
                        break
                if event.event == "agent.session.turn.output_text.delta":
                    stage.setdefault("first_text_ms", _elapsed(start))
                if event.event == "agent.session.turn.completed":
                    end = json.loads(event.data)
                    check(end.get("status") == "completed" and end["thread_id"] == run["thread_id"]
                          and end["run_id"] == run["run_id"], "终态事件未关联到本轮执行")
                    if reconnect and "first_tool_ms" in stage:
                        check(stage.get("sse_resumed"), "首轮未执行工具事件重连")
                    stage["sse_events"] = len(seen)
                    return
                if event.event == "error" or event.event.split(".")[-1] in {"failed", "cancelled", "rejected", "interrupted", "yielded"}:
                    stage["terminal"] = event.event.split(".")[-1]
                    raise AssertionError("运行未完成，事件为 " + event.event)
            else:
                break
    raise CheckFailure("未收到本轮完成事件")


def _history(client, path, key, stage, trace):
    receipt = client.get(path + "/receipt", params={"idempotency_key": key}).raise_for_status().json()
    check(receipt["run_id"] == stage["run_id"], "回执与执行不一致")
    stage["turn_id"] = receipt["turn_id"]
    target = path + "/turns/" + stage["turn_id"]
    messages, cursor = [], None
    try:
        for _ in range(6):
            params = {"before_message_id": cursor} if cursor else {}
            page = client.get(target + "/items", params=params).raise_for_status().json()
            messages.extend(page["messages"])
            cursor = page["next_before_message_id"]
            if not cursor:
                break
    finally:
        calls = trace.reconcile(stage, messages)
    stage["model_operations"] = sum(m["is_model_operation"] for m in messages)
    check(not cursor and sum(m["role"] == "user" for m in messages) == 1, "历史分页异常或重复用户输入")
    snapshot = client.get(target).raise_for_status().json()
    stage["usage"] = snapshot["usage"]
    stage["status"] = snapshot["status"]
    check(snapshot["status"] == "completed" and len(snapshot["runs"]) == 1, "轮次没有唯一完成的执行段")
    return calls, (snapshot.get("output") or {}).get("content", "")


def _turn(client, result, prompt, label, trace):
    stage = {"stage": label, "phase": "submit", "calls": []}
    result["turns"].append(stage)
    start = perf_counter()
    path = f"{SESSIONS}/{result['thread_id']}"
    key = str(uuid4())
    body = {"events": [{"type": "agent.session.input.message", "input": [{
        "role": "user", "content": [{"type": "input_text", "text": prompt}],
    }], "options": {"tool_approval_mode": "always_trust"}}]}

    def submit():
        return client.post(path + "/events", headers={"Idempotency-Key": key}, json=body).raise_for_status().json()

    run = submit()
    check(run.get("input_id"), "没有输入回执")
    stage.update(input_id=run["input_id"], accepted_ms=_elapsed(start))
    first = len(result["turns"]) == 1
    if first:
        check(submit()["input_id"] == run["input_id"], "相同幂等键产生重复输入")
        stage["idempotent_replay"] = True
    if run.get("request_events_url"):
        run = _wait_for_event(client, run["request_events_url"], "run_created")
    check(run.get("run_id") and run["thread_id"] == result["thread_id"], "没有获得本会话运行")
    stage.update(run_id=run["run_id"], dispatched_ms=_elapsed(start), phase="stream")
    trace.write(stage, "dispatched")
    try:
        _stream(client, run, stage, start, first, trace)
    except Exception:
        stage["elapsed_ms"] = _elapsed(start)
        try:
            _history(client, path, key, stage, trace)
        except Exception as recovery:
            stage["history_error"] = type(recovery).__name__
        raise
    stage.update(elapsed_ms=_elapsed(start), phase="history")
    calls, answer = _history(client, path, key, stage, trace)
    stage["phase"] = "validation"
    return calls, answer


def _check_step(stage, index, date, tool, files, params):
    expected = {"name": "call_image_mcp", "tool": tool, "files": files, "arguments": params, "other_fields": 0}
    context = {"step": index + 1, "date": date}
    if index >= stage["tool_calls"]:
        raise Divergence("missing_call", "tool", tool, None, **context)
    step = stage["calls"][index]
    context["call_id"] = step["tool_call_id"]
    step.update(expected=expected, date=date)
    for key, value in expected.items():
        if step[key] != value:
            category = "tool_order" if key in {"name", "tool"} else "artifact_link" if key == "files" and "image" in files else "arguments"
            raise Divergence(category, key, value, step[key], **context)
    if step["status"] != "completed" or "error_kind" in step:
        raise Divergence("tool_error", "status", "completed", step.get("error_kind", step["status"]), **context)
    if not step["report_path"] or not step["report_path"].endswith("/report.json"):
        raise Divergence("tool_output", "report_path", "report.json", step["report_path"], **context)
    return step, context


def _check_audit(stage, expected_count):
    calls = stage["calls"]
    if len(calls) != stage["tool_calls"]:
        raise Divergence("audit", "unpersisted", 0, len(calls) - stage["tool_calls"],
                         call_id=calls[stage["tool_calls"]]["tool_call_id"])
    if len(calls) > expected_count:
        raise Divergence("extra_call", "tool_calls", expected_count, len(calls),
                         step=expected_count + 1, call_id=calls[expected_count]["tool_call_id"])
    seen = set()
    for index, call in enumerate(calls, 1):
        call_id = call["tool_call_id"]
        if not call_id or call_id == REDACTED or call_id in seen:
            raise Divergence("audit", "tool_call_id", "unique", call_id, step=index, call_id=call_id)
        seen.add(call_id)
        events = [e["event"] for e in call["events"]]
        if call.get("changed_fields"):
            raise Divergence("audit", "changed_fields", [], call["changed_fields"], step=index, call_id=call_id)
        if events not in (["requested", "started", "finished"], ["started", "finished"]):
            raise Divergence("audit", "events", "started → finished", events, step=index, call_id=call_id)


def _validate(client, result, calls, content, daily, tools):
    stage = result["turns"][-1]

    def fetch(path):
        check(path.startswith("/workspace/outputs/vision/") and ".." not in path.split("/"), "产物路径越界")
        params = {"thread_id": result["thread_id"], "path": path}
        return client.get(WORKSPACE + "/download", params=params).raise_for_status().content

    for offset, (day, (mask, truth)) in enumerate(daily.items()):
        date = truth["date"]
        sources = {"nir": "/workspace/" + _band(day, 2), "red": "/workspace/" + _band(day, 1)}
        reports = []
        for n, (field, param, key) in enumerate((("mean", {"profile": "earth_bench_v2"}, "mean"),
                                                  ("fraction", {"threshold": 0.3}, "fraction_above"))):
            index = 2 * offset + n
            step, context = _check_step(stage, index, date, tools[n], sources, param)
            stage["phase"] = "artifact"
            try:
                record = json.loads(calls[index]["output"]["content"])
                report = json.loads(fetch(step["report_path"]))
                if record.get("tool_name") != tools[n] or report != {
                    "tool_name": tools[n], "sources": sources, "result": record["result"]
                }:
                    raise Divergence("artifact", "report", "matches tool output", "mismatch", **context)
                reports.append(step["report_path"])
                if n == 0:
                    image, = step["images"]
                    with Image.open(BytesIO(fetch(image))) as raster:
                        check(raster.mode == "F" and raster.format == "TIFF", "输出应为浮点 TIFF")
                        actual = np.asarray(raster)
                        if actual.shape != mask.shape:
                            raise Divergence("artifact", "shape", mask.shape, actual.shape, **context)
                        bad = int((~np.isclose(actual, mask, rtol=1e-6, atol=1e-6)).sum())
                        if bad:
                            raise Divergence("tool_value", "pixels_mismatched", 0, bad, **context)
                    sources = {"image": image}
            except Divergence:
                raise
            except (AssertionError, ValueError, KeyError, TypeError, OSError, httpx.HTTPError) as exc:
                raise Divergence("artifact", "download_or_decode", "valid", type(exc).__name__, **context) from exc
            measured = step["result"].get(key)
            step["expected_result"] = {key: truth[field]}
            if measured is None or abs(measured - truth[field]) >= 1e-6:
                raise Divergence("tool_value", key, truth[field], measured, **context)
            step["checked"] = True
        result["daily"].append({**truth, "mask": image, "reports": reports})

    _check_audit(stage, 2 * len(daily))
    stage["phase"] = "answer_format"
    answer = _answer(content)
    rows = answer.get("days")
    if not isinstance(rows, list) or len(rows) != len(daily):
        raise Divergence("answer_format", "days", len(daily), len(rows) if isinstance(rows, list) else None)
    fields = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("date"), str):
            fields[row["date"]] = row
    for index, (_, truth) in enumerate(daily.values()):
        date = truth["date"]
        if date not in fields:
            raise Divergence("answer_format", "date", date, "missing or duplicate", date=date)
        for n, key in enumerate(("mean", "fraction")):
            step = stage["calls"][2 * index + n]
            actual = number(fields[date].get(key))
            step["answer_value"] = actual
            if actual is None or abs(actual - truth[key]) > 0.000051:
                raise Divergence("answer_value", key, truth[key], actual, step=2*index+n+1,
                                 call_id=step["tool_call_id"], date=date)
    stage["phase"] = "verified"


def _query(first, last, code, tools):
    marker = f"请记住验收码 EO125-CODE={code}，最后一轮再返回。" if first == 1 else ""
    return f"""日内瓦湖 2022 年 8 月日序列分析。{marker}只处理本批 EO125-RANGE={first}-{last}，首尾都含。
EO125-TOOLS={tools[0]},{tools[1]}。每天严格顺序调用两次 call_image_mcp，按日期升序处理。
第一步 tool_name={tools[0]}，files 中 nir 为 /workspace/Geneva-Lake_sur_refl_b02_2022-08-DD.tif，
red 同名将 b02 换成 b01，DD 换为两位日号。arguments 取 {{"profile":"earth_bench_v2"}}。
第二步 tool_name={tools[1]}，files.image 使用上步 images[0] 的实际路径，arguments 取 {{"threshold":0.3}}。
取第一步 result.mean 和第二步 result.fraction_above。禁止其他工具、直接调用 MCP、委派或猜测结果。
只输出 JSON {{"days":[{{"date":"YYYY-MM-DD","mean":数值,"fraction":数值}}]}}，一天一项，至少保留六位小数。"""


def run(client, args, result, trace):
    inputs = {d: _reference(args.data, d) for d in range(1, args.days + 1)}
    start = perf_counter()
    thread = client.post(SESSIONS, headers={"Idempotency-Key": str(uuid4())}, json={
        "agent_id": DEFAULT_AGENT_ID, "config_snapshot": {"model_spec": args.model_spec},
    }).raise_for_status().json()
    result["thread_id"] = thread["thread_id"]
    print("thread", result["thread_id"], flush=True)
    for day in inputs:
        for band in (1, 2):
            name = _band(day, band)
            upload = client.post(WORKSPACE + "/upload", data={"thread_id": thread["thread_id"]},
                                 files={"file": (name, (args.data / name).read_bytes(), "image/tiff")})
            check(upload.raise_for_status().json()["path"] == "/workspace/" + name, "波段文件保存失败")
    result["prepare_ms"] = _elapsed(start)
    code = uuid4().hex[:12]
    tools = (args.mcp + "_ndvi", args.mcp + "_statistics")
    for first in range(1, args.days + 1, args.batch):
        last = min(args.days, first + args.batch - 1)
        calls, answer = _turn(client, result, _query(first, last, code, tools), f"{first}-{last}", trace)
        _validate(client, result, calls, answer, {i: inputs[i] for i in range(first, last + 1)}, tools)
        trace.write(result["turns"][-1], "verified")
        print("validated days", last, flush=True)
        args.report.write_text(json.dumps(result, indent=2))

    audit = inputs[min(2, args.days)][1]
    prompt = f"""EO125-FINAL 根据前面所有批次结果，找出日均 NDVI 最高的日期和均值。
同时回忆首轮验收码，以及 EO125-AUDIT={audit['date']} 当天超过阈值的像元比例。禁止调用工具。
只输出 JSON {{"code":"验收码","count":总天数,"peak":"YYYY-MM-DD","mean":数值,"audit_fraction":数值}}，至少六位小数。"""
    _, content = _turn(client, result, prompt, "final", trace)
    stage = result["turns"][-1]
    _check_audit(stage, 0)
    stage["phase"] = "answer_format"
    summary = _answer(content)
    peak = max(result["daily"], key=lambda x: x["mean"])
    selected = summary.get("peak")
    stage["answer"] = {
        "code_match": summary.get("code") == code, "count": number(summary.get("count")),
        "peak": selected if isinstance(selected, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", selected) else None,
        "mean": number(summary.get("mean")), "audit_fraction": number(summary.get("audit_fraction")),
    }
    for key, expected in {"code_match": True, "count": args.days, "peak": peak["date"],
                          "mean": peak["mean"], "audit_fraction": audit["fraction"]}.items():
        actual = stage["answer"][key]
        if key in {"mean", "audit_fraction"}:
            match = actual is not None and abs(actual - expected) <= 0.000051
        else:
            match = actual == expected
        if not match:
            raise Divergence("recall" if key in {"code_match", "audit_fraction"} else "aggregation",
                             key, expected, actual)
    stage["phase"] = "session_integrity"
    turns = result["turns"]
    for key in ("input_id", "run_id", "turn_id"):
        check(len({s[key] for s in turns}) == len(turns), "不同轮次复用了 " + key)
    history = client.get(f"{SESSIONS}/{thread['thread_id']}/turns", params={"limit": 100}).raise_for_status().json()
    check({s["turn_id"] for s in turns} == {item["id"] for item in history["data"]}, "会话多出或丢失轮次")
    check(len({p for row in result["daily"] for p in row["reports"]}) == 2 * args.days, "报告被覆盖")
    times = sorted(ms for stage in turns for ms in stage["tool_ms"])
    stage["phase"] = "verified"
    trace.write(stage, "verified")
    result.update(passed=True, peak_date=summary["peak"], mean=summary["mean"], total_ms=_elapsed(start),
                  tool_p95_ms=times[math.ceil(len(times) * 0.95) - 1] if times else None,
                  run_ms=sum(s["elapsed_ms"] for s in turns), model_operations=sum(s["model_operations"] for s in turns))


def _failure(result, trace, exc):
    stage = result["turns"][-1] if result["turns"] else {}
    result["error"] = type(exc).__name__
    details = {"category": stage.get("phase", "setup"), "exception": result["error"]}
    if isinstance(exc, Divergence):
        details.update(exc.detail)
    elif isinstance(exc, CheckFailure):
        details["reason"] = str(exc)
    elif isinstance(exc, httpx.HTTPStatusError):
        details["http_status"] = exc.response.status_code
    if "terminal" in stage:
        details["terminal"] = stage["terminal"]
    if not isinstance(exc, Divergence):
        for index, call in enumerate(stage.get("calls", []), 1):
            if call.get("error_kind") or call["status"] == "error":
                details.update(category="tool_error", step=index, tool_call_id=call["tool_call_id"],
                               actual=call.get("error_kind", "error"))
                break
    result["failure"] = {**details, "stage": stage.get("stage"), "run_id": stage.get("run_id")}
    trace.write(stage, "failed", failure=result["failure"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="Earth-Bench-V2 的 data/question125 目录")
    parser.add_argument("--mcp", required=True, help="公共 MCP 目录中地球观测服务的前缀")
    parser.add_argument("--model-spec", default=os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC"))
    parser.add_argument("--email", help="专用测试用户的邮箱。交互输入密码，替代 AGENT_STACK_SMOKE_TOKEN")
    parser.add_argument("--base-url", default=os.getenv("AGENT_STACK_SMOKE_BASE_URL", "http://127.0.0.1:5050"))
    parser.add_argument("--days", type=int, choices=range(1, 31), default=30)
    parser.add_argument("--batch", type=int, choices=range(1, 31), default=5)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--isolated", action="store_true", help="确认使用专用测试账号和环境，各轮显式信任工具调用")
    args = parser.parse_args()
    token = os.getenv("AGENT_STACK_SMOKE_TOKEN")
    if not args.isolated or not (token or args.email) or not args.model_spec:
        parser.error("请确认 --isolated，指定模型并提供测试用户的 --email 或 AGENT_STACK_SMOKE_TOKEN")
    if not re.fullmatch(r"[\w.-]+", args.mcp):
        parser.error("MCP 工具前缀无效")
    result = {"case": "Earth-Bench-V2/125", "attempt": uuid4().hex, "model": args.model_spec, "days": args.days, "batch": args.batch, "passed": False, "turns": [], "daily": []}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    trace = ToolTrace(args.report, result)
    try:
        with httpx.Client(base_url=args.base_url, timeout=180) as client:
            if args.email:
                login = client.post("/api/auth/login", json={"email": args.email, "password": getpass("测试用户密码 ")})
                token = login.raise_for_status().json()["access_token"]
            client.headers["Authorization"] = "Bearer " + token
            run(client, args, result, trace)
    except Exception as exc:
        _failure(result, trace, exc)
        raise
    finally:
        args.report.write_text(json.dumps(result, indent=2))
    print(args.report, "passed")


if __name__ == "__main__":
    main()
