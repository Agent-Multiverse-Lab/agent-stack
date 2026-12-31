"""用真实模型验证对话、搜索、协作和工具审批的 HTTP/SSE 流程。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from getpass import getpass
from unittest import SkipTest
from uuid import uuid4

import httpx
from httpx_sse import connect_sse

from test.e2e.api.sessions import SESSIONS, create_session, event, message, resume_after_cleanup
from test.support.agent_stream import (
    COLLABORATION_QUERY,
    DEFAULT_AGENT_ID,
    DEFAULT_QUERY,
    _wait_for_event,
    follow_run,
    send_turn,
)
from test.support.langfuse import check_turn_traces

DEFAULT_BASE_URL = "http://127.0.0.1:5050"


def _completed_turn(client, thread, run_id):
    path = f"{SESSIONS}/{thread}"
    run = client.get(f"{path}/runs/{run_id}").raise_for_status().json()
    turn = client.get(f"{path}/turns/{run['turn_id']}").raise_for_status().json()
    assert run["status"] == turn["status"] == "completed"
    assert turn["thread_id"] == thread and turn["result_run_id"] == run_id
    output = turn["output"]
    assert output and output["role"] == "assistant" and output["content"].strip(), "没有最终答复"
    assert output["run"]["run_id"] == run_id
    return turn


def _chat(client, thread, query, *, collaboration=False):
    run_id = send_turn(client, thread, query, collaboration=collaboration)
    turn = _completed_turn(client, thread, run_id)
    if query == DEFAULT_QUERY:
        items = client.get(f"{SESSIONS}/{thread}/turns/{turn['id']}/items").raise_for_status().json()
        calls = [call for row in items["messages"] for call in row["tool_calls"] if call["name"] == "web_search"]
        assert calls and all(call["status"] == "completed" for call in calls), "未成功执行网络搜索"
        sources = [
            result["url"] for call in calls for result in json.loads(call["output"]["content"])["results"]
        ]
        assert any(url and url in turn["output"]["content"] for url in sources), "答复没有引用实际检索结果"
    return turn


def _run_live(
    base_url: str, agent_id: str, model_spec: str, query: str, token: str | None,
    email: str | None = None, password: str | None = None, *, collaboration: bool = False,
) -> str:
    with httpx.Client(base_url=base_url, timeout=240) as client:
        if not token:
            login = client.post("/api/auth/login", json={"email": email, "password": password})
            token = login.raise_for_status().json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        thread = create_session(client, agent_id=agent_id, config_snapshot={"model_spec": model_spec})
        turn = _chat(client, thread, query, collaboration=collaboration)
        return turn["result_run_id"]


@contextmanager
def _live_session():
    token = os.getenv("AGENT_STACK_SMOKE_TOKEN")
    if not token:
        raise SkipTest("真实 Agent 冒烟测试需配置 AGENT_STACK_SMOKE_TOKEN 和 AGENT_STACK_SMOKE_MODEL_SPEC")
    model_spec = os.getenv("AGENT_STACK_SMOKE_MODEL_SPEC")
    if not model_spec:
        raise AssertionError("请在 AGENT_STACK_SMOKE_MODEL_SPEC 中指定已启用的 provider_id:model_id")
    with httpx.Client(
        base_url=os.getenv("AGENT_STACK_SMOKE_BASE_URL", DEFAULT_BASE_URL),
        headers={"Authorization": f"Bearer {token}"}, timeout=240,
    ) as client:
        thread = create_session(client, config_snapshot={"model_spec": model_spec})
        yield client, thread


def test_leader_agent_stream_smoke():
    with _live_session() as (client, thread):
        _chat(client, thread, DEFAULT_QUERY)


def test_collaboration_returns_results_from_two_independent_turns():
    with _live_session() as (client, thread):
        _chat(client, thread, COLLABORATION_QUERY, collaboration=True)


def test_streamed_text_matches_the_saved_reply():
    with _live_session() as (client, thread):
        accepted = event(client, thread, message("只回复一句简短的问候语，不调用工具。")).raise_for_status().json()
        parts = []
        with connect_sse(client, "GET", accepted["stream_url"]) as source:
            source.response.raise_for_status()
            for frame in source.iter_sse():
                payload = frame.json()
                assert payload["run_id"] == accepted["run_id"] and payload["thread_id"] == thread
                if frame.event == "agent.session.turn.output_text.delta":
                    parts.append(payload["delta"])
                elif frame.event == "agent.session.turn.completed":
                    assert payload["status"] == "completed"
                    break
                elif frame.event in {"agent.session.turn.failed", "agent.session.turn.cancelled", "agent.session.turn.interrupted"}:
                    raise AssertionError(f"对话提前结束，收到 {frame.event}")
            else:
                raise AssertionError("没有收到对话完成事件")
        turn = _completed_turn(client, thread, accepted["run_id"])
        assert turn["id"] == accepted["turn_id"]
        assert "".join(parts).strip() == turn["output"]["content"].strip()


def test_second_turn_reads_first_turn_context():
    with _live_session() as (client, thread):
        code = uuid4().hex[:8]
        first = _chat(client, thread, f"本次会话的验证码是 {code}。请记住它，只回答已收到，不使用工具。")
        second = _chat(client, thread, "请原样回复上一轮的验证码，不使用工具。")
        assert first["id"] != second["id"] and first["result_run_id"] != second["result_run_id"]
        assert code in second["output"]["content"]


def test_reject_tool_approval_resumes_the_same_turn_without_writing():
    with _live_session() as (client, thread):
        path = f"{SESSIONS}/{thread}"
        target = {"thread_id": thread, "path": f"/workspace/approval-{uuid4().hex}.txt"}
        download = "/api/sandbox/workspace/download"
        assert client.get(download, params=target).status_code == 404
        prompt = (
            f"只调用一次 execute 执行命令 touch {target['path']}。"
            "如果用户拒绝，停止操作并回复已取消，不能换用其他工具或重试。"
        )
        run = event(client, thread, message(prompt, tool_approval_mode="default")).raise_for_status().json()
        interrupted = _wait_for_event(client, run["stream_url"], "agent.session.turn.interrupted")
        assert interrupted["run_id"] == run["run_id"] and interrupted["thread_id"] == thread
        turn_path = f"{path}/turns/{run['turn_id']}"
        pending = client.get(turn_path).raise_for_status().json()
        assert pending["status"] == "requires_action" and pending["waitpoint"]["kind"] == "human"
        interaction = client.get(path).raise_for_status().json()["pending_interaction"]
        assert interaction["name"] == "tool_approval" and interaction["created_by_run_id"] == run["run_id"]
        question, = interaction["questions"]
        assert question["tool_name"] == "execute" and target["path"] in question["question"]
        assert client.get(download, params=target).status_code == 404
        resume = {
            "type": "agent.session.input.resume", "turn_id": run["turn_id"], "expected_run_id": run["run_id"],
            "waitpoint_id": pending["waitpoint"]["id"],
            "response": {"type": "answer", "answers": {question["question_id"]: "reject"}},
        }
        stale = event(client, thread, {**resume, "waitpoint_id": str(uuid4())})
        assert stale.status_code == 409 and stale.json()["detail"] == "等待点已变化"
        assert client.get(turn_path).raise_for_status().json()["waitpoint"] == pending["waitpoint"]
        accepted = resume_after_cleanup(client, thread, resume)
        assert accepted["turn_id"] == run["turn_id"] and accepted["run_id"] != run["run_id"]
        completed = _completed_turn(client, thread, follow_run(client, thread, accepted))
        assert completed["id"] == pending["id"] and completed["waitpoint"] is None
        assert client.get(download, params=target).status_code == 404
        check_turn_traces(completed, run["run_id"], accepted["run_id"])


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
