"""在独立 API 环境测量固定回答的多用户并发。仅由 performance 入口显式调用。"""

import json
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx
import psycopg
from httpx_sse import connect_sse
from redis import Redis

from test.e2e.api.conftest import _process, _stack
from test.e2e.api.sessions import configure_replay, create_session, event, login, message
from test.support.agent_stream import _wait_for_event
from test.support.load_metrics import matrix, summarize


@contextmanager
def workers(env, count):
    # 每次只等待刚启动的进程完成首次巡检，避免把前一组的心跳当作就绪。
    key = f"{env['ARQ_QUEUE_NAME']}:recovery:{socket.gethostname()}"
    with Redis.from_url(env["REDIS_URL"]) as redis, ExitStack() as stack:
        processes = []
        for _ in range(count):
            redis.delete(key)
            process = stack.enter_context(_process("backend.worker.worker_main", env=env))
            processes.append(process)
            deadline = time.monotonic() + 90
            while not redis.exists(key):
                assert process.poll() is None and time.monotonic() < deadline, "等待 Worker 启动失败"
                time.sleep(0.1)
        yield
        assert all(proc.poll() is None for proc in processes), "采样期间有 Worker 提前退出"


def measure(client, thread, prompt):
    start = time.perf_counter()
    run = event(client, thread, message(prompt)).raise_for_status().json()
    # 上一轮刚完成时仍可能在清理。等待新输入实际派发，端到端计时包含这段等待。
    if run.get("request_events_url"):
        run = _wait_for_event(client, run["request_events_url"], "run_created")
    assert run.get("run_id") and run.get("stream_url"), "输入未派发为可订阅的执行段"
    parts = []
    first = None
    with connect_sse(client, "GET", run["stream_url"]) as source:
        source.response.raise_for_status()
        for frame in source.iter_sse():
            payload = frame.json()
            assert payload["thread_id"] == thread and payload["run_id"] == run["run_id"]
            if frame.event == "agent.session.turn.output_text.delta" and payload["delta"]:
                first = first or time.perf_counter()
                parts.append(payload["delta"])
            elif frame.event == "agent.session.turn.completed":
                assert payload["status"] == "completed" and "".join(parts) == "回放完成"
                return {
                    "id": run["run_id"],
                    "first_ms": (first - start) * 1000,
                    "total_ms": (time.perf_counter() - start) * 1000,
                }
    raise AssertionError("响应未正常完成")


def run_user(client, thread, rounds):
    samples = []
    for i in range(rounds):
        try:
            samples.append(measure(client, thread, f"perf-{i}"))
        except (AssertionError, KeyError, ValueError, httpx.HTTPError) as exc:
            samples.append({"error": type(exc).__name__})
    return samples


def sample(url, model, db, concurrency, rounds):
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=concurrency) as pool:
        users = []
        for _ in range(concurrency):
            client = stack.enter_context(httpx.Client(base_url=url, timeout=90, trust_env=False))
            login(client)
            users.append((client, create_session(client, config_snapshot={"model_spec": model})))
        start = time.perf_counter()
        futures = [pool.submit(run_user, *user, rounds) for user in users]
        samples = [row for future in futures for row in future.result()]
        elapsed = time.perf_counter() - start
    # 从同一数据库的持久时间戳测创建至领取间隔，客户端计时包含网络与 SSE。
    for row in samples:
        if "error" not in row:
            wait, = db.execute(
                "SELECT EXTRACT(EPOCH FROM started_at - created_at) * 1000 FROM agent_run WHERE id = %s AND agent_status = 'completed'",
                (row.pop("id"),),
            ).fetchone()
            row["queue_ms"] = float(wait)
    return summarize(samples, elapsed)


def test_capacity(infrastructure, replay_model, tmp_path):
    plan = matrix(os.environ)
    results = []
    output = Path(os.environ.get("TEST_REPORT_DIR", ".pytest_cache")) / "performance.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    with _stack(infrastructure, tmp_path) as (url, env):
        with httpx.Client(base_url=url, timeout=90, trust_env=False) as admin:
            login(admin, env["ADMIN_EMAILS"])
            model = configure_replay(admin, replay_model.url)
        with psycopg.connect(env["LANGGRAPH_DATABASE_URL"], autocommit=True) as db:
            for count, concurrency, rounds in plan:
                with workers(env, count):
                    result = sample(url, model, db, concurrency, rounds)
                results.append({"workers": count, "users": concurrency, "rounds": rounds, **result})
                output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    assert all(row["errors"] == 0 for row in results), results
