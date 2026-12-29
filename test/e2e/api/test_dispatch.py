"""不启动消费者，验证客户端可观察到的派发、排队和撤回结果。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from test.e2e.api.sessions import SESSIONS, event, message
from test.support.agent_stream import _wait_for_event


def test_retried_submission_has_one_receipt_turn_and_user_message(client, session):
    path = f"{SESSIONS}/{session}"
    key = str(uuid4())
    text = "请阅读这份报告"
    first = event(client, session, message(text), key=key).raise_for_status().json()
    retry = event(client, session, message(text), key=key).raise_for_status().json()
    receipt = client.get(path + "/receipt", params={"idempotency_key": key}).raise_for_status().json()
    for field in ("event_id", "input_id", "run_id", "turn_id"):
        assert first[field] and first[field] == retry[field] == receipt[field]
    conflict = event(client, session, message("不同输入"), key=key)
    assert conflict.status_code == 409 and conflict.json()["detail"] == "Idempotency-Key 已用于其他输入或控制操作"
    assert client.get(path + "/receipt", params={"idempotency_key": key}).raise_for_status().json() == receipt
    turns = client.get(path + "/turns").raise_for_status().json()["data"]
    assert [turn["id"] for turn in turns] == [first["turn_id"]]
    items = client.get(path + "/items").raise_for_status().json()["messages"]
    assert [item["content"] for item in items if item["role"] == "user"] == [text]


def test_invalid_input_rolls_back_and_key_can_be_reused(client, session):
    key = str(uuid4())
    path = f"{SESSIONS}/{session}"
    invalid = event(client, session, message("取消这次输入", model="deepseek:missing"), key=key)
    assert invalid.status_code == 404 and invalid.json()["detail"] == "模型未配置"
    missing = client.get(path + "/receipt", params={"idempotency_key": key})
    assert missing.status_code == 404 and missing.json()["detail"] == "回执不存在"
    assert not client.get(path + "/turns").raise_for_status().json()["data"]
    accepted = event(client, session, message("有效输入"), key=key).raise_for_status().json()
    assert accepted["run_id"] and accepted["turn_id"]


def test_empty_message_and_conflicting_stream_filters_are_rejected(client, session):
    path = f"{SESSIONS}/{session}"
    empty = event(client, session, message("  "))
    assert empty.status_code == 422 and empty.json()["detail"] == "请输入消息或添加附件"
    assert client.get(path + "/items").raise_for_status().json()["messages"] == []
    run = event(client, session, message("第一条有效输入")).raise_for_status().json()
    params = {"run_id": run["run_id"], "input_id": run["input_id"]}
    conflict = client.get(path + "/events", params=params)
    assert conflict.status_code == 400 and conflict.json()["detail"] == "只能指定一个事件来源"
    dispatched = _wait_for_event(client, path + "/events?input_id=" + run["input_id"], "run_created")
    assert dispatched["run_id"] == run["run_id"]


def test_stale_controls_and_foreign_cursor_leave_the_current_run_intact(client, session):
    path = f"{SESSIONS}/{session}"
    active = event(client, session, message("保留这轮对话")).raise_for_status().json()
    controls = {"turn_id": active["turn_id"], "expected_run_id": active["run_id"]}
    stale = event(client, session, {
        "type": "agent.session.input.cancel", **controls, "expected_run_id": str(uuid4()),
    })
    assert stale.status_code == 409 and stale.json()["detail"] == "执行段不属于目标轮次"
    resume = event(client, session, {
        "type": "agent.session.input.resume", **controls, "waitpoint_id": str(uuid4()),
        "response": {"type": "answer", "answers": {"decision": "reject"}},
    })
    assert resume.status_code == 409 and resume.json()["detail"] == "等待点已变化"
    invalid = client.get(active["stream_url"], headers={"Last-Event-ID": f"{uuid4()}:1-0"})
    assert invalid.status_code == 400 and invalid.json()["detail"] == "无效的会话事件游标"
    assert client.get(path).raise_for_status().json()["active_run"]["run_id"] == active["run_id"]
    assert not client.get(path + "/queue").raise_for_status().json()["requests"]


def test_queue_order_and_cancelling_waiting_input(client, session):
    path = f"{SESSIONS}/{session}"
    current = event(client, session, message("当前任务")).raise_for_status().json()
    waiting = [event(client, session, message(text)).raise_for_status().json() for text in ("先处理", "后处理")]
    assert [item["queue_position"] for item in waiting] == [1, 2]
    assert all(item["status"] == "queued" and item["run_id"] is None for item in waiting)
    pending = client.get(path + "/queue").raise_for_status().json()["requests"]
    assert [item["request_id"] for item in pending] == [item["input_id"] for item in waiting]
    target = waiting[0]["input_id"]
    cancel = {"type": "agent.session.input.cancel_input", "input_id": target}
    key = str(uuid4())
    for _ in range(2):
        event(client, session, cancel, key=key).raise_for_status()
    assert client.get(path + "/inputs/" + target).raise_for_status().json()["status"] == "cancelled"
    cancelled = _wait_for_event(client, waiting[0]["request_events_url"], "cancelled")
    assert cancelled["request_id"] == target and cancelled["thread_id"] == session
    detail = client.get(path).raise_for_status().json()
    assert detail["active_run"]["run_id"] == current["run_id"]
    assert [item["content"] for item in detail["queued_requests"]] == ["后处理"]


def test_cancel_pending_run_then_continue_queue_and_follow_sse(client, session):
    path = f"{SESSIONS}/{session}"
    first = event(client, session, message("取消这个任务")).raise_for_status().json()
    next_input = event(client, session, message("随后执行")).raise_for_status().json()
    cancel = {
        "type": "agent.session.input.cancel", "turn_id": first["turn_id"], "expected_run_id": first["run_id"],
    }
    assert event(client, session, cancel).raise_for_status().json()["status"] == "cancelled"
    cancelled = _wait_for_event(client, first["stream_url"], "agent.session.turn.cancelled")
    assert cancelled["run_id"] == first["run_id"] and cancelled["status"] == "cancelled"
    assert cancelled["error"] == "执行已取消"
    queue = client.get(path + "/queue").raise_for_status().json()["queue"]
    assert queue["can_continue"] is True and queue["paused_reason"] == "cancelled"
    key = str(uuid4())
    resume = {"type": "agent.session.input.continue"}
    started = event(client, session, resume, key=key).raise_for_status().json()
    retried = event(client, session, resume, key=key).raise_for_status().json()
    dispatched = _wait_for_event(client, next_input["request_events_url"], "run_created")
    assert dispatched["request_id"] == next_input["input_id"]
    assert started["run_id"] == retried["run_id"] == dispatched["run_id"] != first["run_id"]
    assert dispatched["stream_url"] == started["stream_url"]
    assert not client.get(path + "/queue").raise_for_status().json()["requests"]


def test_reject_while_busy_leaves_active_turn_and_queue_intact(client, session):
    path = f"{SESSIONS}/{session}"
    first = event(client, session, message("保留任务")).raise_for_status().json()
    refused = event(client, session, message("有任务时拒绝", mode="reject")).raise_for_status().json()
    assert refused["status"] == "rejected" and not refused["run_id"]
    assert client.post(path + "/archive").status_code == 409
    detail = client.get(path).raise_for_status().json()
    assert detail["active_run"]["run_id"] == first["run_id"]
    assert not detail["queued_requests"]
    assert [item["content"] for item in detail["messages"] if item["role"] == "user"] == ["保留任务"]


def test_private_run_and_queue_cannot_be_read_or_cancelled(client, session, other):
    path = f"{SESSIONS}/{session}"
    key = str(uuid4())
    active = event(client, session, message("我的任务"), key=key).raise_for_status().json()
    waiting = event(client, session, message("下一条")).raise_for_status().json()
    for suffix in ("/inputs/" + waiting["input_id"], "/runs/" + active["run_id"], "/turns/" + active["turn_id"]):
        assert client.get(path + suffix).status_code == 200
        assert other.get(path + suffix).status_code == 404
    assert other.get(path + "/receipt", params={"idempotency_key": key}).status_code == 404
    with other.stream("GET", active["stream_url"]) as stream:
        assert stream.status_code == 404
    cancel = {"type": "agent.session.input.cancel_input", "input_id": waiting["input_id"]}
    assert event(other, session, cancel).status_code == 404
    pending = client.get(path + "/queue").raise_for_status().json()["requests"]
    assert [item["request_id"] for item in pending] == [waiting["input_id"]]


def test_schedule_edit_disable_and_delete(client, session, other):
    endpoint = "/api/scheduled-tasks"
    payload = {
        "thread_id": session, "query": "整理周报",
        "start_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(), "interval_minutes": 60,
    }
    headers = {"Idempotency-Key": str(uuid4())}
    task = client.post(endpoint, json=payload, headers=headers).raise_for_status().json()
    retry = client.post(endpoint, json=payload, headers=headers).raise_for_status().json()
    assert task["schedule_id"] == retry["schedule_id"] and task["enabled"]
    path = endpoint + "/" + task["schedule_id"]
    assert other.get(path).status_code == 404
    assert other.delete(path).status_code == 404
    client.patch(path, json={"query": "整理月报", "enabled": False}).raise_for_status()
    saved = client.get(path).raise_for_status().json()
    assert not saved["enabled"] and saved["query"] == "整理月报"
    assert client.delete(path).status_code == 204
    assert client.get(path).status_code == 404


def test_run_now_retries_create_exactly_one_scheduled_input(client, session):
    payload = {
        "thread_id": session, "query": "收集今天的资料",
        "start_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }
    task = client.post("/api/scheduled-tasks", json=payload).raise_for_status().json()
    path = "/api/scheduled-tasks/" + task["schedule_id"]
    key = {"Idempotency-Key": str(uuid4())}
    first = client.post(path + "/run-now", headers=key).raise_for_status().json()
    retry = client.post(path + "/run-now", headers=key).raise_for_status().json()
    assert first["occurrence_id"] == retry["occurrence_id"]
    assert first["trigger"] == "manual" and first["status"] == "submitted"
    assert len(client.get(path + "/occurrences").raise_for_status().json()) == 1
    request = client.get(f"{SESSIONS}/{session}/inputs/{first['request_id']}").raise_for_status().json()
    assert request["content"] == payload["query"] and request["run_id"] == first["run_id"]
