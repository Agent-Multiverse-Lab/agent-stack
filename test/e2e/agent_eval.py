"""用公开会话 API 评测 Agent 执行流程。--plan 离线检查，--isolated 显式运行。"""

import argparse
import hashlib
import json
import math
import os
import re
from collections import Counter
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
from PIL import Image

from test.e2e.earth_bench import DEFAULT_AGENT_ID, SESSIONS, WORKSPACE, CheckFailure, _turn
from test.support.eval_process import POLICY, score, workspace_paths
from test.support.eval_trace import Audit


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def records(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def catalog(dest):
    """只读数据清单，保留独立的检索约束。题库目录中的代码不进入执行环境。"""
    checks = {r["id"]: r for r in records(dest / "checks.jsonl")}
    bank = {}
    for row in records(dest / "rgb.jsonl"):
        key = row["id"]
        if (
            key in bank
            or row["modality"] != "RGB"
            or row["evaluation"] != POLICY
            or row["kind"] not in ("original", "retrieval")
            or not row["question"].strip()
        ):
            raise ValueError("无效的 RGB 评测条目 " + key)
        if row["kind"] == "retrieval":
            check = checks[key]
            if (
                row["assets"]
                or check["modality"] != "RGB"
                or not check["sites"]
                or not check["models"]
                or check["task"] not in ("fraction", "green", "count", "compare")
            ):
                raise ValueError("无效的检索流程 " + key)
            row = {**check, **row}
        elif (
            not row["assets"]
            or len(set(workspace_paths(row))) != len(row["assets"])
            or len(row["assets"]) != len(row["asset_sha256"])
        ):
            raise ValueError("无效的原图清单 " + key)
        bank[key] = row
    return bank


def fingerprint(spec):
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def select(bank, dest, args):
    if args.retry:
        if not re.fullmatch("[a-f0-9]{32}", args.retry):
            raise ValueError("请指定原批次 ID")
        batch = load(dest / "batches" / args.retry / "summary.json")
        selected = []
        for job in batch["jobs"]:
            if job["process"] == "passed":
                continue
            spec = bank[job["case"]]
            if fingerprint(spec) != job["fingerprint"]:
                raise ValueError("原题或输入已变更，请重新选择用例 " + spec["id"])
            selected.append(spec)
    elif args.case:
        selected = [bank[key] for key in args.case]
    else:
        selected = [r for r in bank.values() if args.suite in ("all", r["kind"])]
    if args.limit:
        selected = selected[: args.limit]
    return selected * args.repeat


def assets(root, spec):
    """只允许题库内的原图，阻止目录越界、软链接逃逸及构建后的内容变动。"""
    base = (root / "samples").resolve()
    for file, digest in zip(spec["assets"], spec.get("asset_sha256", []), strict=True):
        path = (root / file).resolve(strict=True)
        if (
            not path.is_relative_to(base)
            or Path(file).is_absolute()
            or path.name != Path(file).name
            or path.suffix.lower() not in (".png", ".jpg", ".jpeg")
        ):
            raise ValueError("invalid_asset_path")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("input_changed")
        yield path, data


def image_limit(data):
    with Image.open(BytesIO(data)) as image:
        if image.mode != "RGB" or getattr(image, "n_frames", 1) != 1:
            raise ValueError("non_rgb_image")
        return len(data) > 8 * 1024 * 1024 or image.width * image.height > 8_000_000


def plan(root, selected):
    warnings = []
    for spec in {row["id"]: row for row in selected}.values():
        for site in spec.get("sites", {}).values():
            digest = site["snapshot"]["sha256"]
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("invalid_snapshot")
            path = root / "samples/more/fallback" / (digest + ".png")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("snapshot_changed")
            if image_limit(data):
                warnings.append(spec["id"])
        for _, data in assets(root, spec):
            if image_limit(data):
                warnings.append(spec["id"])
    return dict(
        evaluation=POLICY,
        attempts=len(selected),
        kinds=dict(Counter(r["kind"] for r in selected)),
        image_tool_limit_cases=sorted(set(warnings)),
    )


def message(spec, attempt, prefix):
    if spec["kind"] == "retrieval":
        return spec["question"] + f" 本次只使用 {prefix}_ 前缀的工具。每次调用参数 attempt 均为 {attempt}。"
    choices = "\n".join(f"{chr(65 + i)}. {v}" for i, v in enumerate(spec.get("choices") or []))
    files = "\n".join(workspace_paths(spec))
    return (
        spec["question"]
        + "\n"
        + choices
        + "\n本题原图已放在以下工作区路径，按列出的顺序对应题图。\n"
        + files
        + "\n请逐图实际使用 call_image_mcp 调用已挂载的视觉工具，只使用上述原图。若有异常请说明出错步骤。"
    )


def run_case(client, root, folder, spec, args):
    start = perf_counter()
    case = spec["id"]
    state = {"turns": []}
    trace = Audit(folder, args.mcp if spec["kind"] == "retrieval" else "", workspace_paths(spec))
    phase = "prepare"
    failure = None
    limits = []
    try:
        if spec["kind"] == "retrieval":
            save(folder / "case.json", spec)
        files = list(assets(root, spec))
        limits = [path.name for path, data in files if image_limit(data)]
        phase = "session"
        thread = (
            client.post(
                SESSIONS,
                headers={"Idempotency-Key": str(uuid4())},
                json={"agent_id": args.agent, "config_snapshot": {"model_spec": args.model_spec}},
            )
            .raise_for_status()
            .json()
        )
        state["thread_id"] = thread["thread_id"]
        phase = "upload"
        for path, data in files:
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            t = perf_counter()
            reply = (
                client.post(
                    WORKSPACE + "/upload",
                    data={"thread_id": thread["thread_id"]},
                    files={"file": (path.name, data, mime)},
                )
                .raise_for_status()
                .json()
            )
            if reply.get("path") != "/workspace/" + path.name:
                raise ValueError("unexpected_upload_path")
            trace.write({}, "uploaded", file=path.name, ms=round((perf_counter() - t) * 1000, 1))
        phase = "submit"
        _turn(client, state, message(spec, folder.name, args.mcp), case, trace)
    except Exception as exc:
        stage = state["turns"][-1] if state["turns"] else {}
        phase = stage.get("phase", phase)
        reason = {
            "prepare": "input_changed",
            "session": "session_error",
            "upload": "upload_error",
            "submit": "submit_error",
            "stream": "stream_error",
            "history": "history_error",
        }.get(phase, "agent_transport")
        if stage.get("terminal"):
            reason = "turn_" + stage["terminal"]
        elif isinstance(exc, httpx.TimeoutException):
            reason = "timeout"
        failure = dict(reason=reason, phase=phase, exception=type(exc).__name__)
        if isinstance(exc, CheckFailure):
            # 仅 CheckFailure 使用测试客户端定义的固定提示。服务端错误文本不得写入报告。
            failure["check"] = str(exc)
        if isinstance(exc, httpx.HTTPStatusError):
            failure["http_status"] = exc.response.status_code
        trace.write(stage, "execution_error", **failure)
    finally:
        (folder / "closed").touch()
    trace.flush_unmatched()
    report = score(folder, spec, trace.calls, failure)
    stage = state["turns"][-1] if state["turns"] else {}
    if limits:
        report["image_tool_limit_files"] = limits
    if state.get("thread_id") and stage.get("run_id"):
        # 仅记录应用已提供给 Langfuse 的检索字段。是否上报由实际 Worker 的配置决定。
        report["langfuse_lookup"] = {
            "session_id": state["thread_id"],
            "metadata": {"s2c_run_id": stage["run_id"]},
        }
    report.update(
        attempt=folder.name,
        thread_id=state.get("thread_id"),
        agent=args.agent,
        model=args.model_spec,
        elapsed_ms=round((perf_counter() - start) * 1000, 1),
        turn={
            k: stage[k]
            for k in (
                "input_id",
                "turn_id",
                "run_id",
                "status",
                "terminal",
                "phase",
                "first_event_ms",
                "first_tool_ms",
                "first_text_ms",
                "accepted_ms",
                "dispatched_ms",
                "elapsed_ms",
                "sse_events",
                "sse_resumed",
                "idempotent_replay",
                "model_operations",
                "history_error",
                "tool_calls",
            )
            if k in stage
        },
    )
    return report


def summarize(batch):
    jobs = batch["jobs"]
    times = sorted(j["elapsed_ms"] for j in jobs if "elapsed_ms" in j)
    totals = Counter(j["process"] for j in jobs)

    def percentile(q):
        return times[math.ceil(q * len(times)) - 1] if times else None

    batch["summary"] = dict(
        planned=len(jobs),
        completed=len(times),
        status=dict(totals),
        tools=sum(j.get("tool_calls", 0) for j in jobs),
        first_failures=dict(Counter(j["first_failure"]["reason"] for j in jobs if "first_failure" in j)),
        p50_ms=percentile(0.5),
        p95_ms=percentile(0.95),
    )


def run_batch(client, root, selected, args):
    # backend 初始化会读取 .env。仅在评测目标和测试客户端已确定后加载。
    from backend.infrastructure.observability import log_identifier, logger

    dest = root / "reports/retrieval"
    batch_id = uuid4().hex
    index = dest / "batches" / batch_id / "summary.json"
    index.parent.mkdir(parents=True, mode=0o700)
    batch = dict(
        batch_id=batch_id,
        started_at=datetime.now(UTC).isoformat(),
        evaluation=POLICY,
        agent=args.agent,
        model=args.model_spec,
        retry_of=args.retry,
        jobs=[
            dict(case=s["id"], attempt=uuid4().hex, fingerprint=fingerprint(s), process="pending")
            for s in selected
        ],
    )
    summarize(batch)
    save(index, batch)
    print("Eval", batch_id, index, flush=True)
    for spec, job in zip(selected, batch["jobs"], strict=True):
        folder = dest / "attempts" / job["attempt"]
        folder.mkdir(parents=True, mode=0o700)
        job["process"] = "running"
        summarize(batch)
        save(index, batch)
        case_id = "/".join(log_identifier(part) for part in job["case"].split("/"))
        logger.info("agent.eval start batch_id=%s case=%s attempt=%s", batch_id, case_id, job["attempt"])
        start = perf_counter()
        try:
            report = run_case(client, root, folder, spec, args)
        except Exception as exc:
            failure = {"reason": "evaluator_error", "exception": type(exc).__name__}
            report = dict(
                case=spec["id"],
                attempt=folder.name,
                evaluation=POLICY,
                process="failed",
                first_failure=failure,
                issues=[failure],
                elapsed_ms=round((perf_counter() - start) * 1000, 1),
                calls=[],
            )
        report["batch_id"] = batch_id
        save(folder / "report.json", report)
        job.update(
            process=report["process"],
            elapsed_ms=report["elapsed_ms"],
            tool_calls=len(report["calls"]) + len(report.get("unpaired_agent_calls", [])),
        )
        if report.get("first_failure"):
            job["first_failure"] = report["first_failure"]
        if report.get("langfuse_lookup"):
            job["langfuse_lookup"] = report["langfuse_lookup"]
        summarize(batch)
        save(index, batch)
        run_id = log_identifier(report.get("turn", {}).get("run_id"))
        log = logger.info if job["process"] == "passed" else logger.warning
        log(
            "agent.eval finish batch_id=%s case=%s attempt=%s run_id=%s thread_id=%s status=%s duration_ms=%s",
            batch_id, case_id, job["attempt"], run_id, log_identifier(report.get("thread_id")),
            job["process"], job["elapsed_ms"],
        )
        for issue in report["issues"]:
            logger.warning(
                "agent.eval issue attempt=%s run_id=%s step=%s tool=%s tool_call_id=%s reason=%s phase=%s exception=%s",
                job["attempt"], run_id, issue.get("step", "-"), log_identifier(issue.get("tool")),
                log_identifier(issue.get("tool_call_id")), log_identifier(issue.get("reason")),
                log_identifier(issue.get("phase")), log_identifier(issue.get("exception")),
            )
        print(job["case"], job["process"], job.get("first_failure", {}).get("reason", ""), flush=True)
    print(json.dumps(batch["summary"], ensure_ascii=False))
    return batch


def positive(text):
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return n


def main(default_root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=default_root, required=default_root is None)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="仅核对用例和本地输入")
    mode.add_argument("--isolated", action="store_true", help="在隔离测试环境提交真实会话并信任本轮工具")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--case", action="append", help="原题或改编题的 ID，可重复指定")
    source.add_argument("--suite", choices=("original", "retrieval", "all"))
    source.add_argument("--retry", help="只重跑指定批次中未通过或中断的尝试")
    parser.add_argument("--repeat", type=positive, default=1)
    parser.add_argument("--limit", type=positive)
    parser.add_argument("--agent", default=DEFAULT_AGENT_ID)
    parser.add_argument("--mcp", default=os.getenv("AGENT_EVAL_MCP", ""))
    parser.add_argument("--base-url", default=os.getenv("AGENT_STACK_SMOKE_BASE_URL", "http://127.0.0.1:5050"))
    parser.add_argument("--model-spec", default=os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC"))
    args = parser.parse_args()
    root = args.data_root.resolve()
    dest = root / "reports/retrieval"
    try:
        selected = select(catalog(dest), dest, args)
        if args.plan:
            print(json.dumps(plan(root, selected), indent=2))
            return
    except (OSError, ValueError, KeyError) as exc:
        parser.error("题单或输入检查失败 " + str(exc))
    if not selected:
        print("没有待运行的用例")
        return
    token = os.getenv("AGENT_STACK_SMOKE_TOKEN")
    if not token or not args.model_spec:
        parser.error("请配置测试用户令牌和聊天模型")
    if any(r["kind"] == "retrieval" for r in selected) and not re.fullmatch(r"[\w.-]+", args.mcp):
        parser.error("检索题需提供已挂载的影像库 MCP 名称")
    with httpx.Client(
        base_url=args.base_url, headers={"Authorization": "Bearer " + token}, timeout=180, trust_env=False
    ) as client:
        batch = run_batch(client, root, selected, args)
    if any(job["process"] != "passed" for job in batch["jobs"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
