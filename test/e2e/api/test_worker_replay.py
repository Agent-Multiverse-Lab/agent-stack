"""真实 Worker 消费会话输入，模型调用留在本机。"""

import json
import time
from threading import Event
from uuid import uuid4

import httpx
import pytest
from httpx_sse import connect_sse

from test.e2e.api.sessions import SESSIONS, create_session, event, login, message, resume_after_cleanup
from test.support.agent_stream import _wait_for_event, follow_run
from test.support.langfuse import check_turn_traces


def test_successful_stream_reconnects_and_matches_persisted_output(replay_stack):
    client, model = replay_stack
    thread = create_session(client, config_snapshot={"model_spec": model})
    path = f"{SESSIONS}/{thread}"
    run = event(client, thread, message("请确认收到")).raise_for_status().json()
    with connect_sse(client, "GET", run["stream_url"]) as source:
        source.response.raise_for_status()
        first = next(source.iter_sse())
        assert first.event == "agent.session.turn.started" and first.id

    with connect_sse(client, "GET", run["stream_url"], headers={"Last-Event-ID": first.id}) as source:
        source.response.raise_for_status()
        rest = list(source.iter_sse())
    assert rest and rest[-1].event == "agent.session.turn.completed", [frame.event for frame in rest]
    assert all(frame.id != first.id and frame.event != first.event for frame in rest)
    assert all(frame.json()["run_id"] == run["run_id"] and frame.json()["thread_id"] == thread for frame in rest)
    text = "".join(frame.json()["delta"] for frame in rest if frame.event == "agent.session.turn.output_text.delta")
    assert text == "回放完成"
    segment = client.get(path + "/runs/" + run["run_id"]).raise_for_status().json()
    turn = client.get(path + "/turns/" + run["turn_id"]).raise_for_status().json()
    assert segment["status"] == turn["status"] == "completed"
    assert segment["finished_at"] and turn["completed_at"]
    assert turn["result_run_id"] == run["run_id"] and turn["output"]["content"] == text
    detail = client.get(path).raise_for_status().json()
    assert detail["active_run"] is None
    assert [m["content"] for m in detail["messages"] if m["role"] == "assistant"] == [text]


def test_reused_tool_id_keeps_each_owners_result(replay_stack, replay_model, monkeypatch):
    admin, model = replay_stack
    call_id = "functions.calculator:0"

    def reply(body):
        last = body["messages"][-1]
        if last["role"] == "tool":
            return {"content": str(last["content"])}
        value = 17 if "first-owner" in str(last["content"]) else 83
        return {"tool_calls": [{
            "id": call_id,
            "type": "function",
            "function": {"name": "calculator", "arguments": json.dumps({"a": value, "b": 2})},
        }]}

    monkeypatch.setattr(replay_model, "reply", reply)
    with (
        httpx.Client(base_url=admin.base_url, timeout=120, trust_env=False) as first,
        httpx.Client(base_url=admin.base_url, timeout=120, trust_env=False) as second,
    ):
        runs = []
        for client, query in ((first, "first-owner"), (second, "second-owner")):
            login(client)
            thread = create_session(client, config_snapshot={"model_spec": model})
            run = event(client, thread, message(query)).raise_for_status().json()
            runs.append((client, thread, run))
        for client, thread, run in runs:
            assert follow_run(client, thread, run) == run["run_id"]

        # 两次调用都结算后再读各自的历史，覆盖先写入的结果被后一次覆盖的情形。
        for (client, thread, run), value in zip(runs, (17, 83), strict=True):
            path = f"{SESSIONS}/{thread}"
            detail = client.get(path).raise_for_status().json()
            tool, = [item for item in detail["messages"] if item["role"] == "tool"]
            assert tool["run"]["run_id"] == run["run_id"]
            call, = [call for item in detail["messages"] for call in item["tool_calls"]]
            assert (call["tool_call_id"], call["name"], call["status"]) == (call_id, "calculator", "completed")
            assert call["args"] == {"a": value, "b": 2}
            assert call["output"]["content"] == tool["content"] == str(value + 2)
            peer = second if client is first else first
            assert peer.get(path).status_code == 404


@pytest.mark.parametrize("cancel_first", [False, True], ids=["complete", "cancel-then-continue"])
def test_queued_retry_executes_only_once(replay_stack, replay_model, monkeypatch, cancel_first):
    client, model = replay_stack
    thread = create_session(client, config_snapshot={"model_spec": model})
    path = f"{SESSIONS}/{thread}"
    blocked, release = Event(), Event()
    requests = []

    def reply(body):
        last = body["messages"][-1]["content"]
        requests.append(str(last))
        if "第一轮回放" in str(last):
            blocked.set()
            if not release.wait(45):
                return {"content": "回放超时"}
            return {"content": "第一轮完成"}
        return {"content": "第二轮完成"}

    monkeypatch.setattr(replay_model, "reply", reply)
    first = event(client, thread, message("第一轮回放")).raise_for_status().json()
    try:
        assert blocked.wait(90), "Worker 未进入模型调用"
        key = str(uuid4())
        second = event(client, thread, message("第二轮回放"), key=key).raise_for_status().json()
        retry = event(client, thread, message("第二轮回放"), key=key).raise_for_status().json()
        assert second["status"] == "queued" and second["run_id"] is None
        assert second["input_id"] == retry["input_id"]
        queue = client.get(path + "/queue").raise_for_status().json()["requests"]
        assert [q["request_id"] for q in queue] == [second["input_id"]]
        if cancel_first:
            cancel = {
                "type": "agent.session.input.cancel", "turn_id": first["turn_id"], "expected_run_id": first["run_id"],
            }
            event(client, thread, cancel).raise_for_status()
    finally:
        release.set()

    if cancel_first:
        cancelled = _wait_for_event(client, first["stream_url"], "agent.session.turn.cancelled")
        assert cancelled["run_id"] == first["run_id"]
        # Run 已发出取消事件时，Turn 可能还在清理检查点。等清理完成后才允许继续。
        # Worker 每 30 秒巡检，预留两个周期和清理时间。
        deadline = time.monotonic() + 75
        while True:
            turn = client.get(path + "/turns/" + first["turn_id"]).raise_for_status().json()
            if not turn["cancellation_pending"]:
                break
            assert time.monotonic() < deadline, "首轮取消后检查点仍未清理"
            time.sleep(0.5)
        assert turn["status"] == "cancelled" and turn["output"] is None
        paused = client.get(path + "/queue").raise_for_status().json()
        assert paused["queue"]["paused_reason"] == "cancelled"
        assert [q["request_id"] for q in paused["requests"]] == [second["input_id"]]
        event(client, thread, {"type": "agent.session.input.continue"}).raise_for_status()
    else:
        assert follow_run(client, thread, first) == first["run_id"]
    next_run = _wait_for_event(client, second["request_events_url"], "run_created")
    assert next_run["request_id"] == second["input_id"] and next_run["run_id"] != first["run_id"]
    assert follow_run(client, thread, next_run) == next_run["run_id"]
    turns = client.get(path + "/turns").raise_for_status().json()["data"]
    assert len(turns) == 2
    assert len(requests) == 2 and "第二轮回放" in requests[1]
    if not cancel_first:
        initial = client.get(path + "/turns/" + first["turn_id"]).raise_for_status().json()
        assert initial["output"]["content"] == "第一轮完成"
    last, = [turn for turn in turns if turn["id"] != first["turn_id"]]
    final = client.get(path + "/turns/" + last["id"]).raise_for_status().json()
    assert final["result_run_id"] == next_run["run_id"] and final["output"]["content"] == "第二轮完成"
    assert client.get(path + "/queue").raise_for_status().json()["requests"] == []
    if cancel_first:
        check_turn_traces(turn, first["run_id"])


def test_rejected_tool_id_reused_during_resume_and_retry(replay_stack, replay_model, monkeypatch):
    client, model = replay_stack
    calls = iter([("execute", {"command": "echo skipped"}), ("calculator", {"a": 17, "b": 2})])

    def reply(body):
        request = next(calls, None)
        if request is None:
            return {"content": str(body["messages"][-1]["content"])}
        name, args = request
        return {"tool_calls": [{
            "id": "call_0", "type": "function", "function": {"name": name, "arguments": json.dumps(args)},
        }]}

    monkeypatch.setattr(replay_model, "reply", reply)
    thread = create_session(client, config_snapshot={"model_spec": model})
    path = f"{SESSIONS}/{thread}"
    run = event(client, thread, message("拒绝命令后计算", tool_approval_mode="default")).raise_for_status().json()
    _wait_for_event(client, run["stream_url"], "agent.session.turn.interrupted")
    turn_url = path + "/turns/" + run["turn_id"]
    pending = client.get(turn_url).raise_for_status().json()
    question, = client.get(path).raise_for_status().json()["pending_interaction"]["questions"]
    assert question["tool_name"] == "execute"
    resume = {
        "type": "agent.session.input.resume", "turn_id": run["turn_id"], "expected_run_id": run["run_id"],
        "waitpoint_id": pending["waitpoint"]["id"],
        "response": {"type": "answer", "answers": {question["question_id"]: "reject"}},
    }
    key = str(uuid4())
    accepted = resume_after_cleanup(client, thread, resume, key=key)
    assert follow_run(client, thread, accepted) == accepted["run_id"]
    replay = event(client, thread, resume, key=key).raise_for_status().json()
    assert replay["run_id"] == accepted["run_id"]
    turn = client.get(turn_url).raise_for_status().json()
    assert [item["run_id"] for item in turn["runs"]] == [run["run_id"], accepted["run_id"]]
    assert turn["status"] == "completed" and turn["output"]["content"] == "19"
    history = client.get(turn_url + "/items").raise_for_status().json()["messages"]
    rejected, executed = [item for item in history if item["role"] == "tool"]
    assert rejected["started_at"] is None and executed["started_at"] is not None
    denied, = rejected["tool_calls"]
    result, = executed["tool_calls"]
    assert denied["tool_call_id"] == result["tool_call_id"] == "call_0"
    assert (denied["name"], denied["status"], denied["output"]["status"]) == ("execute", "error", "error")
    assert (result["name"], result["status"], result["output"]["content"]) == ("calculator", "completed", "19")


def test_disabled_owner_cannot_resume_then_rejection_keeps_one_turn(replay_stack, replay_model, monkeypatch):
    admin, model = replay_stack
    target = f"/workspace/{uuid4().hex}.txt"
    model_calls = []

    def reply(body):
        model_calls.append(body["messages"][-1]["role"])
        if model_calls[-1] == "tool":
            return {"content": "已取消写入"}
        return {"tool_calls": [{
            "id": "call_" + uuid4().hex,
            "type": "function",
            "function": {"name": "execute", "arguments": json.dumps({"command": f"touch {target}"})},
        }]}

    monkeypatch.setattr(replay_model, "reply", reply)
    with httpx.Client(base_url=admin.base_url, timeout=120, trust_env=False) as owner:
        user = login(owner)
        thread = create_session(owner, config_snapshot={"model_spec": model})
        path = f"{SESSIONS}/{thread}"
        def denied_while_disabled(data):
            user_path = f"/api/admin/users/{user['id']}"
            key = str(uuid4())
            admin.patch(user_path, json={"is_active": False}).raise_for_status()
            try:
                assert owner.get(path).status_code == 401
                assert event(owner, thread, data, key=key).status_code == 401
            finally:
                admin.patch(user_path, json={"is_active": True}).raise_for_status()
            assert owner.get(path + "/receipt", params={"idempotency_key": key}).status_code == 404
            return key

        request = message("请求写入", tool_approval_mode="default")
        key = denied_while_disabled(request)
        empty = owner.get(path).raise_for_status().json()
        assert empty["active_run"] is None and not empty["queued_requests"] and not empty["messages"]
        assert owner.get(path + "/turns").raise_for_status().json()["data"] == []
        assert model_calls == []

        # 恢复账号后复用原来的键，拒绝的请求不得占用它。
        run = event(owner, thread, request, key=key).raise_for_status().json()
        interrupted = _wait_for_event(owner, run["stream_url"], "agent.session.turn.interrupted")
        assert interrupted["run_id"] == run["run_id"] and len(model_calls) == 1
        turn_url = path + "/turns/" + run["turn_id"]
        pending = owner.get(turn_url).raise_for_status().json()
        assert pending["status"] == "requires_action" and pending["waitpoint"]["kind"] == "human"
        interaction = owner.get(path).raise_for_status().json()["pending_interaction"]
        question, = interaction["questions"]
        assert question["tool_name"] == "execute" and target in question["question"]
        resume = {
            "type": "agent.session.input.resume", "turn_id": run["turn_id"], "expected_run_id": run["run_id"],
            "waitpoint_id": pending["waitpoint"]["id"],
            "response": {"type": "answer", "answers": {question["question_id"]: "reject"}},
        }
        download = "/api/sandbox/workspace/download"
        params = {"thread_id": thread, "path": target}
        assert owner.get(download, params=params).status_code == 404
        resume_key = denied_while_disabled(resume)
        restored = owner.get(turn_url).raise_for_status().json()
        assert restored["waitpoint"] == pending["waitpoint"] and restored["status"] == "requires_action"
        assert [r["run_id"] for r in restored["runs"]] == [run["run_id"]]
        assert restored["current_run_id"] == run["run_id"] and restored["result_run_id"] is None
        assert owner.get(path).raise_for_status().json()["pending_interaction"] == interaction
        assert owner.get(download, params=params).status_code == 404
        assert len(model_calls) == 1

        accepted = resume_after_cleanup(owner, thread, resume, key=resume_key)
        assert accepted["turn_id"] == run["turn_id"] and accepted["run_id"] != run["run_id"]
        assert follow_run(owner, thread, accepted) == accepted["run_id"]
        only, = owner.get(path + "/turns").raise_for_status().json()["data"]
        assert only["id"] == run["turn_id"]
        turn = owner.get(turn_url).raise_for_status().json()
        assert turn["status"] == "completed" and turn["waitpoint"] is None
        assert [r["run_id"] for r in turn["runs"]] == [run["run_id"], accepted["run_id"]]
        assert turn["result_run_id"] == accepted["run_id"]
        assert turn["output"]["content"] == "已取消写入"
        assert len(model_calls) == 2 and model_calls[-1] == "tool"
        history = owner.get(path).raise_for_status().json()["messages"]
        rejected, = [item for item in history if item["role"] == "tool"]
        assert rejected["run"]["run_id"] == accepted["run_id"]
        call, = rejected["tool_calls"]
        assert (call["name"], call["status"]) == ("execute", "error")
        assert call["args"] == {"command": f"touch {target}"}
        assert call["output"]["status"] == "error"
        # 拒绝先于后续回答。即使两条消息被游标分隔，最新一页也必须先返回最终回答。
        page = owner.get(turn_url + "/items", params={"message_limit": 1}).raise_for_status().json()
        answer, = page["messages"]
        assert answer["message_id"] == turn["output"]["message_id"] == page["next_before_message_id"]
        previous = owner.get(turn_url + "/items", params={
            "message_limit": 1, "before_message_id": page["next_before_message_id"],
        }).raise_for_status().json()
        before_answer, = previous["messages"]
        assert before_answer["message_id"] == rejected["message_id"]
        assert owner.get(download, params=params).status_code == 404
        check_turn_traces(turn, run["run_id"], accepted["run_id"])
