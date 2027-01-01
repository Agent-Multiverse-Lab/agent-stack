"""真实 Worker 并行委派后，必须按两个输入的身份恢复同一轮。"""

import json
import time
from threading import Event

from test.e2e.api.sessions import SESSIONS, create_session, event, message
from test.support.agent_stream import follow_run


def _call(key, tool, **params):
    return {"id": key, "type": "function", "function": {"name": tool, "arguments": json.dumps(params)}}


def test_two_children_resume_with_their_own_results(replay_stack, replay_model, monkeypatch):
    client, model = replay_stack
    thread = create_session(client, config_snapshot={"model_spec": model})
    release = Event()
    receipts = []
    observed = []
    answers = {"orchard": "APPLE", "coast": "OCEAN"}

    def reply(body):
        messages = body["messages"]
        for label, answer in answers.items():
            if any(f"member-{label}" in str(m["content"]) for m in messages if m["role"] == "user"):
                return {"content": answer if release.wait(60) else "timeout"}
        tools = [m for m in messages if m["role"] == "tool"]
        if not tools:
            return {"tool_calls": [
                _call(f"create_{key}", "create_session", name=key, description=f"member-{key}")
                for key in answers
            ]}
        if len(tools) == 2 and not receipts:
            receipts.extend(json.loads(m["content"]) for m in tools)
            return {"tool_calls": [_call("wait", "wait_inputs", input_ids=[item["input_id"] for item in receipts])]}
        observed.append(json.loads(tools[-1]["content"]))
        return {"content": "成员已完成"}

    monkeypatch.setattr(replay_model, "reply", reply)
    accepted = event(client, thread, message("并行处理两项工作")).raise_for_status().json()
    try:
        deadline = time.monotonic() + 90
        while True:
            pending = client.get(f"{SESSIONS}/{thread}/turns/{accepted['turn_id']}").raise_for_status().json()
            if (pending["waitpoint"] or {}).get("kind") == "cooperation":
                assert pending["status"] == "in_progress" and pending["current_run_id"] == accepted["run_id"]
                break
            assert not pending["completed_at"] and time.monotonic() < deadline, pending
            time.sleep(0.2)
    finally:
        release.set()
    final_run = follow_run(client, thread, accepted)
    assert final_run != accepted["run_id"]
    turn = client.get(f"{SESSIONS}/{thread}/turns/{accepted['turn_id']}").raise_for_status().json()
    assert turn["result_run_id"] == final_run and turn["output"]["content"] == "成员已完成"
    assert len(receipts) == 2 and len({r["thread_id"] for r in receipts} | {thread}) == 3
    result, = observed
    assert not result["wait_timed_out"] and len(result["results"]) == 2
    by_input = {item["input_id"]: item for item in result["results"]}
    for receipt in receipts:
        member = by_input[receipt["input_id"]]
        assert member["thread_id"] == receipt["thread_id"] and member["root_thread_id"] == thread
        assert member["terminal"] and member["status"] == "completed"
        assert member["result"] == answers[receipt["name"]]
