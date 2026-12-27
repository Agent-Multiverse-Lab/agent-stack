"""校验完整应用的 Agent 路由挂载位置及请求头约定。"""

import unittest

from fastapi import FastAPI

from backend.api.router import api_router


class AgentSessionApiTest(unittest.TestCase):
    def test_session_resources_and_commands(self):
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        paths = app.openapi()["paths"]
        base = "/api/v1/agents/sessions"
        session = base + "/{session_id}"
        for path, methods in {
            "/api/agent": {"get", "post"},
            "/api/agent/settings/answer-feedback": {"get"},
            "/api/agent/settings/cooperation": {"get", "put", "delete"},
            "/api/agent/settings/mcp/catalog": {"get"},
            "/api/agent/{agent_id}": {"get", "put"},
            "/api/agent/{agent_id}/model": {"put"},
            "/api/agent/{agent_id}/prompt": {"put"},
            "/api/agent/{agent_id}/summary": {"put"},
            "/api/v1/agents/": {"get"},
            "/api/v1/agents/files": {"get", "post"},
            base: {"get", "post"},
            base + "/search": {"get"},
            session: {"get", "post"},
            session + "/archive": {"post"},
            session + "/events": {"get", "post"},
            session + "/queue": {"get"},
            session + "/cooperation": {"get"},
            session + "/receipt": {"get"},
            session + "/inputs/{input_id}": {"get"},
            session + "/runs/{run_id}": {"get"},
            session + "/items": {"get"},
            session + "/items/{message_id}/feedback": {"put", "delete"},
            session + "/turns": {"get"},
            session + "/turns/{turn_id}": {"get"},
            session + "/turns/{turn_id}/items": {"get"},
        }.items():
            with self.subTest(path=path):
                self.assertEqual(set(paths[path]), methods)
        self.assertIn("201", paths["/api/agent"]["post"]["responses"])
        for path, status in ((base, "201"), (session + "/events", "202")):
            operation = paths[path]["post"]
            self.assertIn(status, operation["responses"])
            headers = {p["name"] for p in operation["parameters"] if p["in"] == "header" and p["required"]}
            self.assertIn("Idempotency-Key", headers)
        self.assertEqual(
            {path for path in paths if path.startswith("/api/agent/")},
            {
                "/api/agent/{agent_id}", "/api/agent/settings/cooperation", "/api/agent/settings/answer-feedback",
                "/api/agent/settings/mcp", "/api/agent/{agent_id}/mcp",
                "/api/agent/{agent_id}/model", "/api/agent/{agent_id}/prompt",
                "/api/agent/settings/mcp/catalog",
                "/api/agent/settings/web-search", "/api/agent/settings/web-search/defaults/{operation}",
                "/api/agent/settings/web-search/keys/{provider}", "/api/agent/settings/web-search/test",
                "/api/agent/{agent_id}/summary",
            },
        )
        self.assertFalse(any(path.startswith(("/api/chat/", "/api/library")) for path in paths))
