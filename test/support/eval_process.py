"""根据实际的工具调用、输入依赖和异常判断 Agent 的执行过程。"""

import hashlib
import json
import re
from pathlib import Path

POLICY = "agent_execution"
BLOCKERS = {
    "source_changed",
    "source_not_configured",
    "no_coverage",
    "truncated_catalog",
    "invalid_catalog",
    "catalog_error",
    "tile_error",
    "invalid_image",
    "unexpected_image_shape",
    "non_rgb_tile",
    "low_information_tile",
    "response_too_large",
    "model_not_configured",
    "input_changed",
}


def tool_error(message):
    if message.get("error_kind"):
        return message["error_kind"]
    if message.get("status") != "completed":
        return "missing_history" if message.get("status") == "missing_history" else "tool_error"
    if not message.get("tool_call_id") or message.get("changed_request"):
        return "agent_audit_mismatch"
    if message.get("incomplete_events"):
        return "incomplete_tool_events"
    return None


def workspace_paths(spec):
    return ["/workspace/" + Path(f).name for f in spec["assets"]]


def original_steps(spec, audit, report, issue):
    pending = set(workspace_paths(spec))
    seen = set()
    for step, message in enumerate(audit.values(), 1):
        call = dict(message, step=step, ms=message.get("agent_ms"))
        failure = tool_error(message)
        cid = call.get("tool_call_id")
        if cid in seen:
            failure = failure or "duplicate_call_id"
        seen.add(cid)
        if call["tool"] == "call_image_mcp" and call.get("other_inputs"):
            failure = failure or "unexpected_image_input"
        call["ok"] = not failure
        report["calls"].append(call)
        if failure:
            issue(failure, call)
        elif call["tool"] == "call_image_mcp":
            pending.difference_update(call.get("inputs", []))
    if pending:
        report["missing_inputs"] = sorted(pending)
        if not report["issues"]:
            issue("missing_analysis", missing=sorted(pending))


def retrieval_steps(folder, spec, audit, report, issue):
    log = folder / "calls.jsonl"
    started = {}
    ended = {}
    if log.exists():
        with log.open(encoding="utf8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    target = {"start": started, "end": ended}[event["event"]]
                    rid = event["trace_id"]
                    if rid in target:
                        issue("duplicate_receipt")
                    target[rid] = event
                except (ValueError, KeyError, TypeError):
                    issue("invalid_service_log")
    if ended.keys() - started.keys():
        issue("missing_call_start")
    sites = spec["sites"]
    searches, tiles = {}, {}
    analyzed = {site: set() for site in sites}
    seen = set()
    for step, (rid, event) in enumerate(started.items(), 1):
        tool = event["tool"]
        args = event["args"]
        end = ended.get(rid, {})
        reply = end.get("result", {})
        message = audit.get(rid, {}) if audit is not None else {}
        call = dict(
            message,
            step=step,
            tool=tool,
            args=args,
            trace_id=rid,
            started_at=event.get("at"),
            ms=end.get("ms"),
            ok=bool(reply.get("ok")),
        )
        report["calls"].append(call)
        if not call["ok"]:
            issue(
                reply.get("error", "unfinished_call"),
                call,
                **{k: reply[k] for k in ("exception", "observed_sha256") if k in reply},
            )
        if audit is not None:
            cid = message.get("tool_call_id")
            if not message or message.get("tool") != tool or not cid:
                issue("agent_audit_mismatch", call)
            elif cid in seen:
                issue("duplicate_call_id", call)
            elif call["ok"] and (reason := tool_error(message)):
                issue(reason, call)
            if any(e.get("trace_id") not in (None, rid) for e in message.get("events", [])):
                issue("sse_trace_mismatch", call)
            seen.add(cid)
        if not call["ok"]:
            continue
        key = reply.get("site")
        if tool == "search_images":
            if key not in sites or any(args.get(k) != sites[key]["snapshot"][k] for k in ("lon", "lat", "day")):
                issue("wrong_query", call)
                continue
            searches[key] = {item["scene"] for item in reply["items"]}
            call.update(site=key, candidates=len(searches[key]))
        elif tool == "fetch_image":
            if args.get("scene") not in searches.get(key, set()) or args.get("scene") != reply.get("scene"):
                issue("wrong_scene", call)
                continue
            snap = sites[key]["snapshot"]
            tile = reply["tile_id"]
            call.update(site=key, tile_id=tile)
            if tile != snap["sha256"] or any(reply.get(k) != snap[k] for k in ("x", "y", "z")):
                issue("source_changed", call)
                continue
            path = folder / (tile + ".png")
            if (
                not re.fullmatch("[0-9a-f]{64}", tile)
                or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != tile
            ):
                issue("artifact_changed", call)
                continue
            tiles[tile] = key
        elif tool in ("segment_tile", "detect_tile"):
            tile = args.get("tile_id")
            key = tiles.get(tile)
            if not key or reply.get("tile_id") != tile:
                issue("unlinked_input", call)
                continue
            call.update(site=key, tile_id=tile)
            expected = "segment_tile" if spec["task"] in ("fraction", "green") else "detect_tile"
            if tool != expected or args.get("model") not in spec["models"]:
                issue("wrong_model", call)
                continue
            analyzed[key].add(args["model"])
        else:
            issue("unknown_tool", call)

    if audit is not None:
        extras = [m for rid, m in audit.items() if rid not in started]
        if extras:
            report["unpaired_agent_calls"] = extras
            for call in extras:
                issue(call.get("error_kind") or "unpaired_agent_call", call)
    for key in sites:
        if report["issues"]:
            break
        if key not in searches:
            issue("missing_search", site=key)
        elif key not in tiles.values():
            issue("missing_fetch", site=key)
        elif missing := set(spec["models"]) - analyzed[key]:
            issue("missing_analysis", site=key, missing=sorted(missing))


def score(folder, spec, audit=None, failure=None):
    report = {
        "case": spec["id"],
        "evaluation": POLICY,
        "kind": spec.get("kind", "retrieval"),
        "calls": [],
        "issues": [],
    }
    issues = report["issues"]
    if "parent" in spec:
        report["parent"] = spec["parent"]

    def issue(reason, call=None, **details):
        fields = ("step", "tool", "tool_call_id", "trace_id", "site")
        issues.append(
            {"reason": reason, **{k: call[k] for k in fields if call and call.get(k) is not None}, **details}
        )
        if call is not None:
            call.setdefault("error", reason)

    if report["kind"] == "original":
        original_steps(spec, audit or {}, report, issue)
    else:
        retrieval_steps(folder, spec, audit, report, issue)
    if failure:
        # A broken transport can hide all or part of the trace. Preserve observed tool errors.
        observed = [
            i
            for i in issues
            if i["reason"]
            not in {
                "missing_search",
                "missing_fetch",
                "missing_analysis",
                "agent_audit_mismatch",
                "unpaired_agent_call",
                "missing_history",
                "incomplete_tool_events",
            }
        ]
        issues.insert(len(issues) if observed else 0, failure)
    report["process"] = "passed"
    if issues:
        report["first_failure"] = issues[0]
        reason = issues[0]["reason"]
        report["process"] = "blocked" if reason in BLOCKERS or reason.startswith("http_") else "failed"
    return report
