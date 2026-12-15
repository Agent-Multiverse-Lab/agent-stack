"""用真实模型验证搜索或跨会话协作的 HTTP/SSE 流程。"""

from __future__ import annotations

import argparse
import os
import sys
from getpass import getpass
from unittest import SkipTest

import httpx

from test.support.agent_stream import COLLABORATION_QUERY, DEFAULT_AGENT_ID, DEFAULT_QUERY, run_smoke

DEFAULT_BASE_URL = "http://127.0.0.1:5050"


def _run_live(
    base_url: str, agent_id: str, model_spec: str, query: str, token: str | None,
    email: str | None = None, password: str | None = None, *, collaboration: bool = False,
) -> str:
    with httpx.Client(base_url=base_url, timeout=120) as client:
        if not token:
            login = client.post("/api/auth/login", json={"email": email, "password": password})
            token = login.raise_for_status().json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        return run_smoke(client, agent_id, model_spec, query, collaboration=collaboration)


def test_leader_agent_stream_smoke() -> None:
    token = os.getenv("AGENT_STACK_SMOKE_TOKEN")
    if not token:
        raise SkipTest("真实 Agent 冒烟测试需配置 AGENT_STACK_SMOKE_TOKEN 和 AGENT_STACK_SMOKE_MODEL_SPEC")
    model_spec = os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC")
    if not model_spec:
        raise AssertionError("请在 AGENT_STACK_SMOKE_MODEL_SPEC 中指定已启用的 provider_id:model_id")
    _run_live(os.getenv("AGENT_STACK_SMOKE_BASE_URL", DEFAULT_BASE_URL), DEFAULT_AGENT_ID, model_spec, DEFAULT_QUERY, token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("AGENT_STACK_SMOKE_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--agent-id", default=DEFAULT_AGENT_ID)
    parser.add_argument("--model-spec", default=os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC"), help="已启用的聊天模型，格式 provider_id:model_id")
    parser.add_argument("--token", default=os.getenv("AGENT_STACK_SMOKE_TOKEN"))
    parser.add_argument("--email")
    parser.add_argument("--password")
    scenario = parser.add_mutually_exclusive_group()
    scenario.add_argument("--query", default=DEFAULT_QUERY)
    scenario.add_argument("--collaboration", action="store_true", help="验证独立会话内的两轮协作及工具结果")
    args = parser.parse_args()
    if not args.model_spec:
        parser.error("请传入 --model-spec，或设置 AGENT_STACK_SMOKE_MODEL_SPEC。")
    if not args.token and not (args.email and args.password):
        if sys.stdin.isatty():
            args.token = getpass("测试账号临时 Token（不含 Bearer 前缀） ").strip()
        if not args.token:
            parser.error("请设置 AGENT_STACK_SMOKE_TOKEN 或使用测试账号登录。")
    run_id = _run_live(
        args.base_url, args.agent_id, args.model_spec, COLLABORATION_QUERY if args.collaboration else args.query,
        args.token, args.email, args.password, collaboration=args.collaboration,
    )
    print(f"运行 {run_id} 已完成")
