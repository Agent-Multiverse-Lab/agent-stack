"""让真实 Worker 在 MCP 发现失败后继续处理同一会话。"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from uuid import uuid4

import httpx
import pytest

from test.e2e.api.conftest import _process, _stack
from test.e2e.api.sessions import SESSIONS, configure_replay, create_session, event, login, message
from test.support.agent_stream import follow_run


@pytest.fixture(params=["503", "timeout"])
def unavailable_mcp(request):
    # 地址参与 Redis 发现快照的键，随机路径避免端口复用时命中上次的结果。
    path = f"/{uuid4().hex}/mcp"
    initialized = Event()
    disconnected = Event() if request.param == "timeout" else None

    class OfflineHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == path and body.get("method") == "initialize":
                initialized.set()
                if disconnected is not None:
                    # 暂不发送响应，等 Worker 的发现超时主动关闭连接。兜底上限避免回归时无限阻塞。
                    self.connection.settimeout(8)
                    try:
                        if not self.connection.recv(1):
                            disconnected.set()
                    except ConnectionResetError:
                        disconnected.set()
                    except TimeoutError:
                        pass
                    return
            self.send_error(503)

    with ThreadingHTTPServer(("127.0.0.1", 0), OfflineHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}", initialized, disconnected
        finally:
            server.shutdown()
            thread.join()


def test_failed_mcp_discovery_keeps_chat_available(infrastructure, tmp_path, unavailable_mcp, replay_model, monkeypatch):
    endpoint, initialized, disconnected = unavailable_mcp
    servers = {"offline": {"url": endpoint}}
    catalog_path = "/api/agent/settings/mcp/catalog"

    def reply(body):
        if "继续对话" in str(body["messages"][-1]["content"]):
            return {"content": "第二轮完成"}
        return {"content": "第一轮完成"}

    monkeypatch.setattr(replay_model, "reply", reply)
    with (
        _stack(infrastructure, tmp_path, mcp_servers=servers) as (url, env),
        httpx.Client(base_url=url, timeout=120, trust_env=False) as client,
    ):
        login(client, env["ADMIN_EMAILS"])
        model = configure_replay(client, replay_model.url)
        thread = create_session(client, config_snapshot={"model_spec": model})
        path = f"{SESSIONS}/{thread}"
        first = event(client, thread, message("开始对话")).raise_for_status().json()
        assert client.get(catalog_path).raise_for_status().json()["discovered_at"] is None
        assert not initialized.is_set()

        with _process("backend.worker.worker_main", env=env):
            assert follow_run(client, thread, first) == first["run_id"]
            assert initialized.is_set(), "Worker 未发出 MCP initialize 请求"
            if disconnected is not None:
                assert disconnected.wait(1), "MCP 未响应时，Worker 没有在服务端关闭前取消发现请求"
            catalog = client.get(catalog_path).raise_for_status().json()
            assert catalog["discovered_at"]
            server, = catalog["servers"]
            assert server["name"] == "offline" and server["discovery_failed"] is True
            assert server["tools"] == []

            second = event(client, thread, message("继续对话")).raise_for_status().json()
            # 上一段刚结束时，沙箱可能还在回收。排队回执要等 run_created 才有执行编号。
            second_id = follow_run(client, thread, second)
            dispatched = client.get(path + "/inputs/" + second["input_id"]).raise_for_status().json()
            assert dispatched["run_id"] == second_id != first["run_id"]
            run = client.get(path + "/runs/" + second_id).raise_for_status().json()
            assert run["turn_id"] and run["turn_id"] != first["turn_id"]
            detail = client.get(path).raise_for_status().json()
            assert detail["active_run"] is None
            assert [m["content"] for m in detail["messages"] if m["role"] == "assistant"] == ["第一轮完成", "第二轮完成"]
