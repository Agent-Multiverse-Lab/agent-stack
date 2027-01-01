"""提交成功后配置改变，由真实 Worker 在执行阶段结算失败。"""

from httpx_sse import connect_sse

from test.e2e.api.sessions import SESSIONS, configure_chat, create_session, event, message
from test.support.agent_stream import _wait_for_event


def test_provider_disabled_after_enqueue_fails_stream_and_turn(worker_stack):
    admin, worker = worker_stack
    model = configure_chat(admin, enabled=True)
    thread = create_session(admin, config_snapshot={"model_spec": model})
    path = f"{SESSIONS}/{thread}"
    accepted = event(admin, thread, message("读取报告")).raise_for_status().json()
    assert accepted["status"] == "pending"
    configure_chat(admin, enabled=False)
    with worker as process:
        failure = _wait_for_event(admin, accepted["stream_url"], "agent.session.turn.failed")
        assert process.poll() is None
        assert failure["thread_id"] == thread and failure["run_id"] == accepted["run_id"]
        assert failure["status"] == "failed" and failure["error"] == "执行失败"
        assert "chunk" not in failure and "模型供应商已停用" not in str(failure)
        # 断开连接后从第一条事件继续读，不能再下发 started 或泄漏内部异常。
        with connect_sse(admin, "GET", accepted["stream_url"]) as source:
            source.response.raise_for_status()
            started = next(source.iter_sse())
            assert started.event == "agent.session.turn.started" and started.id
        with connect_sse(admin, "GET", accepted["stream_url"], headers={"Last-Event-ID": started.id}) as source:
            source.response.raise_for_status()
            replay = list(source.iter_sse())
        assert replay and all(item.id != started.id and item.event != started.event for item in replay)
        assert replay[-1].event == "agent.session.turn.failed" and replay[-1].json() == failure
        run = admin.get(path + "/runs/" + accepted["run_id"]).raise_for_status().json()
        turn = admin.get(path + "/turns/" + accepted["turn_id"]).raise_for_status().json()
        assert run["status"] == turn["status"] == "failed"
        assert run["finished_at"] and turn["completed_at"]
        assert turn["error"] == {"type": "unexpected_error", "message": "执行失败"}
        assert turn["output"] is None
        assert admin.get(path).raise_for_status().json()["active_run"] is None
        retry = event(admin, thread, message("新输入"))
        assert retry.status_code == 422 and retry.json()["detail"] == "模型供应商已停用"
        assert len(admin.get(path + "/turns").raise_for_status().json()["data"]) == 1
