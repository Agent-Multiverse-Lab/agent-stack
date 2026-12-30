"""在轮次结束后，从 Langfuse 回读 Worker 实际导出的观察记录。"""

import json
import os
from time import sleep
from urllib.parse import urlsplit

import httpx

from test.support.suite_environment import LANGFUSE


def langfuse_settings():
    """仅显式提供的测试项目可接收回放数据。"""
    values = {name: os.getenv(name, "").strip() for name in LANGFUSE}
    if not any(values.values()):
        return {}
    for name, value in values.items():
        if not value:
            raise ValueError(f"缺少 Langfuse 测试配置 {name}")
    try:
        url = urlsplit(values["TEST_LANGFUSE_BASE_URL"])
        local = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        valid = (
            (local or url.scheme == "https") and url.hostname and url.port != 0
            and url.username is None and not url.query and not url.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("TEST_LANGFUSE_BASE_URL 需为无凭据的 HTTPS 地址，本机允许 HTTP")
    return {
        **{name.removeprefix("TEST_"): value for name, value in values.items()},
        "LANGFUSE_TRACING_ENABLED": "true",
        "LANGFUSE_TRACING_ENVIRONMENT": "test",
    }


def _observations(client, turn, run_id):
    # 子观察可能没有 sessionId。按业务 Run 过滤，再独立检查根观察的会话。
    params = {
        "filter": json.dumps([{"type": "stringObject", "column": "metadata", "key": "s2c_run_id", "operator": "=", "value": run_id}]),
        "fields": "core,basic,metadata",
        "fromStartTime": turn["created_at"],
        "toStartTime": turn["completed_at"],
        "limit": 1000,
    }
    while True:
        response = client.get("api/public/v2/observations", params=params)
        if not response.is_success:
            raise AssertionError(f"Langfuse 查询失败，HTTP {response.status_code}")
        page = response.json()
        yield from page["data"]
        cursor = page["meta"].get("cursor")
        if not cursor:
            break
        params["cursor"] = cursor


def _has_run_tree(rows, thread, run_id, run_type):
    roots, parents = set(), set()
    for row in rows:
        meta = row.get("metadata") or {}
        if meta.get("s2c_run_id") != run_id or meta.get("run_type") != run_type:
            continue
        if not row.get("traceId") or not row.get("id") or not row.get("endTime"):
            continue
        parent = row.get("parentObservationId")
        if not parent and row.get("sessionId") == thread:
            roots.add((row["traceId"], row["id"]))
        elif parent and parent != row["id"]:
            parents.add((row["traceId"], parent))
    return bool(roots & parents)


def check_turn_traces(turn, chat_id, resume_id=None):
    settings = langfuse_settings()
    if not settings:
        return
    expected = {chat_id: "chat"}
    if resume_id is not None:
        assert resume_id != chat_id
        expected[resume_id] = "resume"
    runs = {run["run_id"]: run["run_type"] for run in turn["runs"]}
    assert all(runs.get(key) == kind for key, kind in expected.items())
    auth = (settings["LANGFUSE_PUBLIC_KEY"], settings["LANGFUSE_SECRET_KEY"])
    with httpx.Client(base_url=settings["LANGFUSE_BASE_URL"], auth=auth, trust_env=False, timeout=None) as client:
        # 此时轮次已结束。只重读尚未入库的观察，不重发对话或审批请求。
        for attempt in range(60):
            if attempt:
                sleep(0.5)
            for run_id, kind in list(expected.items()):
                if _has_run_tree(_observations(client, turn, run_id), turn["thread_id"], run_id, kind):
                    del expected[run_id]
            if not expected:
                return
            if not attempt:
                print("等待 Langfuse 上报", *expected.values(), flush=True)
    raise AssertionError(f"Langfuse 缺少已结束且父子关系匹配的观察，待核对 Run {expected}")
