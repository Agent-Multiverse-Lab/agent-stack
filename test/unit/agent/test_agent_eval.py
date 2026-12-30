"""断网验证 Agent Eval 的批次、事件对账、失败归因和重跑。"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
from PIL import Image

from test import PROJECT_ROOT
from test.e2e import agent_eval as evaluation
from test.support.eval_process import POLICY, score
from test.support.eval_trace import Audit

SECRET = "DO-NOT-PERSIST-RAW-MESSAGES"
BASE = evaluation.SESSIONS + "/thread"
START = "agent.session.turn.tool.started"
FINISH = "agent.session.turn.tool.finished"


class EvalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "reports/retrieval"
        self.dest.mkdir(parents=True)
        p = self.root / "samples/a.png"
        p.parent.mkdir()
        canvas = BytesIO()
        Image.new("RGB", (2, 2), (40, 80, 120)).save(canvas, format="PNG")
        p.write_bytes(canvas.getvalue())
        self.row = dict(
            id="RGB/1",
            question=SECRET,
            choices=["left", "right"],
            assets=["samples/a.png"],
            asset_sha256=[hashlib.sha256(p.read_bytes()).hexdigest()],
            kind="original",
            modality="RGB",
            evaluation=POLICY,
        )
        self.args = SimpleNamespace(
            agent="LeaderAgent",
            model_spec="test:fixture",
            mcp="sample",
            retry=None,
            repeat=1,
            case=None,
            suite="all",
            limit=None,
        )
        (self.dest / "rgb.jsonl").write_text(json.dumps(self.row) + "\n")
        (self.dest / "checks.jsonl").touch()
        self.mode = "ok"
        self.requests = []
        self.args_image = {
            "tool_name": "demo_detect",
            "files": {"image": "/workspace/a.png"},
            "arguments": {"model": "yolo26n", "key": SECRET},
        }

    def api(self, req):
        self.requests.append(req)
        if req.url.path == evaluation.SESSIONS:
            if self.mode == "timeout":
                raise httpx.ReadTimeout(SECRET)
            return httpx.Response(200, json={"thread_id": "thread"})
        if req.url.path.endswith("/upload"):
            if self.mode == "upload_error":
                return httpx.Response(413, text=SECRET)
            return httpx.Response(200, json={"path": "/workspace/a.png"})
        if req.method == "POST":
            return httpx.Response(
                200,
                json={
                    "thread_id": "thread",
                    "input_id": "input",
                    "run_id": "run",
                    "stream_url": BASE + "/events?cursor=start",
                },
            )
        failed = self.mode in ("error", "stream_only")
        outcome = (
            {"status": "error", "content": "permission denied " + SECRET}
            if failed
            else {"content": '{"result":{"counts":{}}}'}
        )
        if req.url.path.endswith("/events"):
            events = [
                (START, dict(tool_call_id="tool-1", tool_name="call_image_mcp", input=self.args_image)),
                (FINISH, dict(tool_call_id="tool-1", output=outcome)),
                ("agent.session.turn.completed", dict(thread_id="thread", run_id="run", status="completed")),
            ]
            if self.mode == "stream_only":
                events[-1] = ("agent.session.turn.failed", {"message": SECRET})
            if self.mode == "no_call":
                events = events[-1:]
            if self.mode == "missing_finish":
                events.pop(1)
            after = int(req.headers.get("Last-Event-ID", "0"))
            event_text = "".join(
                f"id: {i}\nevent: {name}\ndata: {json.dumps(data)}\n\n"
                for i, (name, data) in enumerate(events, 1)
                if i > after
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=event_text)
        if req.url.path.endswith("/receipt"):
            if self.mode == "stream_only":
                return httpx.Response(503, text=SECRET)
            return httpx.Response(200, json={"turn_id": "turn", "run_id": "run"})
        if req.url.path.endswith("/items"):
            args = self.args_image
            if self.mode == "changed_tool":
                args = dict(args, tool_name="demo_segment")
            calls = [
                dict(
                    tool_call_id="tool-1",
                    name="call_image_mcp",
                    args=args,
                    output=outcome,
                    status="error" if failed else "completed",
                )
            ]
            messages = [
                dict(message_id=1, role="user", tool_calls=[], is_model_operation=False),
                dict(
                    message_id=2,
                    role="tool",
                    sequence=2,
                    duration_ms=80,
                    is_model_operation=False,
                    tool_calls=[] if self.mode == "no_call" else calls,
                ),
            ]
            return httpx.Response(200, json={"messages": messages, "next_before_message_id": None})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "runs": [{}],
                "usage": {},
                "output": None if self.mode == "no_answer" else {"content": "wrong " + SECRET},
            },
        )

    def batch(self, rows):
        with httpx.Client(base_url="http://eval.invalid", transport=httpx.MockTransport(self.api)) as client:
            return evaluation.run_batch(client, self.root, rows, self.args)

    def report(self, job):
        return evaluation.load(self.dest / "attempts" / job["attempt"] / "report.json")

    def test_batch_keeps_receipts_and_ignores_wrong_or_missing_answer(self):
        for mode in ("ok", "no_answer"):
            self.mode = mode
            job = self.batch([self.row])["jobs"][0]
            report = self.report(job)
            self.assertEqual(report["process"], "passed", report)
            self.assertEqual(
                report["langfuse_lookup"], {"session_id": "thread", "metadata": {"s2c_run_id": "run"}}
            )
            self.assertTrue(report["turn"]["sse_resumed"])
            self.assertTrue(report["turn"]["idempotent_replay"])
            self.assertEqual(report["calls"][0]["mcp_tool"], "demo_detect")
            self.assertEqual(report["calls"][0]["model"], "yolo26n")
            self.assertEqual(report["calls"][0]["inputs"], ["/workspace/a.png"])
            self.assertNotIn("answer_values", report)
            call = [r for r in self.requests if r.url.path.endswith("/events") and r.method == "POST"][-1]
            self.assertIn(SECRET, json.loads(call.content)["events"][0]["input"][0]["content"][0]["text"])
        for d in ("attempts", "batches"):
            for path in (self.dest / d).rglob("*.json*"):
                self.assertNotIn(SECRET, path.read_text())

    def test_tool_error_survives_turn_failure_and_missing_history(self):
        for mode in ("error", "stream_only"):
            self.mode = mode
            job = self.batch([self.row])["jobs"][0]
            self.assertEqual(job["process"], "failed")
            self.assertEqual(job["first_failure"]["reason"], "permission")
            self.assertEqual(job["first_failure"]["tool_call_id"], "tool-1")
            if mode == "stream_only":
                report = self.report(job)
                self.assertTrue(any(i["reason"] == "turn_failed" for i in report["issues"]))
                self.assertEqual(report["turn"]["history_error"], "HTTPStatusError")
        for path in (self.dest / "attempts").rglob("*.json*"):
            self.assertNotIn(SECRET, path.read_text())

    def test_system_log_links_attempt_to_tool_and_transport_failures(self):
        with self.assertLogs("s2c") as logs:
            self.mode = "error"
            batch = self.batch([self.row])
            self.mode = "timeout"
            self.batch([self.row])
        attempt = batch["jobs"][0]["attempt"]
        output = "\n".join(logs.output)
        self.assertIn(f"batch_id={batch['batch_id']} case=RGB/1 attempt={attempt}", output)
        self.assertIn(f"dispatched attempt={attempt} run_id=run", output)
        self.assertIn(f"issue attempt={attempt} run_id=run step=1 tool=call_image_mcp tool_call_id=tool-1 reason=permission", output)
        self.assertIn("reason=timeout phase=session exception=ReadTimeout", output)
        self.assertNotIn(SECRET, output)
        self.assertNotIn("/workspace/", output)

    def test_daily_business_log_survives_isolated_process_cleanup(self):
        log_dir = self.root / "retained"
        for marker in ("first", "second"):
            with tempfile.TemporaryDirectory() as work:
                subprocess.run(
                    [
                        sys.executable, "-c",
                        "import sys; from backend.infrastructure.observability import logger; "
                        "logger.info('agent.eval attempt=%s', sys.argv[1])",
                        marker,
                    ],
                    cwd=work,
                    env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT), "AGENT_STACK_LOG_DIR": str(log_dir)},
                    check=True,
                    capture_output=True,
                )
        output = "".join(p.read_text(encoding="utf-8") for p in sorted(log_dir.glob("s2c-????-??-??.log")))
        self.assertEqual(output.count("agent.eval attempt="), 2)
        self.assertIn("attempt=first", output)
        self.assertIn("attempt=second", output)

    def test_timeout_upload_and_skipped_analysis(self):
        for mode, reason in [
            ("timeout", "timeout"),
            ("upload_error", "upload_error"),
            ("no_call", "missing_analysis"),
            ("missing_finish", "incomplete_tool_events"),
            ("changed_tool", "agent_audit_mismatch"),
        ]:
            self.mode = mode
            result = self.batch([self.row])
            self.assertEqual(result["summary"]["first_failures"], {reason: 1})
            self.assertEqual(result["summary"]["status"], {"failed": 1})

    def test_extra_unlisted_input_fails_even_if_expected_image_was_analyzed(self):
        self.args_image["files"]["other"] = "/workspace/" + SECRET
        report = self.report(self.batch([self.row])["jobs"][0])
        self.assertEqual(report["first_failure"]["reason"], "unexpected_image_input")
        self.assertEqual(report["calls"][0]["other_inputs"], 1)
        self.assertNotIn(SECRET, json.dumps(report))

    def test_retry_only_nonpassing_jobs_and_freeze_inputs(self):
        changed = dict(self.row, id="RGB/2", asset_sha256=["a" * 64])
        bank = {r["id"]: r for r in [self.row, changed]}
        first = self.batch([changed, self.row])
        self.assertEqual(first["summary"]["status"], {"blocked": 1, "passed": 1})
        self.args.retry = first["batch_id"]
        selected = evaluation.select(bank, self.dest, self.args)
        self.assertEqual(selected, [changed])
        again = self.batch(selected)
        self.assertNotEqual(first["jobs"][0]["attempt"], again["jobs"][0]["attempt"])
        self.assertEqual(again["retry_of"], first["batch_id"])
        with self.assertRaises(ValueError):
            evaluation.select({"RGB/2": dict(changed, question="changed")}, self.dest, self.args)

    def test_plan_no_requests_and_only_rgb(self):
        bank = evaluation.catalog(self.dest)
        self.args.repeat = 3
        selected = evaluation.select(bank, self.dest, self.args)
        self.assertEqual(evaluation.plan(self.root, selected)["attempts"], 3)
        self.assertFalse(self.requests)
        (self.dest / "rgb.jsonl").write_text(json.dumps(dict(self.row, modality="SAR")))
        with self.assertRaises(ValueError):
            evaluation.catalog(self.dest)
        with self.assertRaises(ValueError):
            evaluation.plan(self.root, [dict(self.row, assets=["reports/retrieval/rgb.jsonl"])])
        path = self.root / "samples/a.png"
        Image.new("L", (3, 3)).save(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "non_rgb_image"):
            evaluation.plan(self.root, [dict(self.row, asset_sha256=[digest])])

    def test_join_mcp_error_and_agent_call_by_trace_id(self):
        rid = "a" * 32
        result = {"ok": False, "trace_id": rid, "error": "model_tool_error"}
        events = [
            dict(event="start", trace_id=rid, tool="detect_tile", args={"model": "small"}),
            dict(event="end", trace_id=rid, result=result, ms=25),
        ]
        (self.root / "calls.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        trace = Audit(self.root, "sample")
        trace.observe({}, FINISH, {"tool_call_id": "t", "output": result}, 100)
        trace.reconcile(
            {},
            [
                dict(
                    message_id=1,
                    tool_calls=[
                        dict(
                            name="sample_detect_tile",
                            tool_call_id="t",
                            status="completed",
                            output={"content": [dict(text=json.dumps(result))]},
                        )
                    ],
                )
            ],
        )
        report = score(self.root, dict(id="sample", sites={"a": {}}, models=["small"]), trace.calls)
        self.assertEqual(report["first_failure"]["reason"], "model_tool_error")
        self.assertEqual(report["first_failure"]["trace_id"], rid)
        self.assertEqual(report["first_failure"]["tool_call_id"], "t")
        self.assertEqual(report["calls"][0]["ms"], 25)
