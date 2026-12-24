import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.dependencies.auth import get_current_user
from backend.api.router.agents import mention_sessions as mentions
from backend.database import get_db


class MentionResourcesTest(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(mentions.router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: object()
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="owner")
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_requires_authentication_and_limits_query(self):
        self.assertEqual(self.client.get("/api/mention/sessions", params={"query": "a" * 257}).status_code, 422)
        self.app.dependency_overrides.pop(get_current_user)
        for path in ("sessions", "mcps?agent_id=chat"):
            self.assertEqual(self.client.get("/api/mention/" + path).status_code, 401)

    def test_title_search_includes_only_the_session_identity_title_and_timestamp(self):
        session = SimpleNamespace(
            thread_id="id", title="Previous results", updated_at=datetime(2026, 12, 23, tzinfo=UTC),
            config_snapshot={"mcps": ["private"]}, messages=["not for the menu"],
        )
        with patch.object(mentions.AgentSessionRepository, "list_top_level_for_user", return_value=[(session, None)]) as search:
            result = self.client.get("/api/mention/sessions", params={"query": " results "})
            search.assert_awaited_once_with(uid="owner", limit=10, query="results")
            self.assertEqual(result.json(), [{
                "thread_id": "id", "title": "Previous results", "updated_at": "2026-12-23T00:00:00Z",
            }])
            self.client.get("/api/mention/sessions")
            search.assert_awaited_with(uid="owner", limit=10, query=None)

    @patch.object(mentions, "list_mcp_servers", return_value=("notes", "search"))
    @patch.object(mentions.AgentRepository, "get_by_slug_for_run_type")
    def test_mcp_candidates_match_the_enabled_chat_agent_and_session_snapshot(self, agent, servers):
        path = "/api/mention/mcps?agent_id=chat"
        agent.return_value = None
        self.assertEqual(self.client.get(path).status_code, 404)
        agent.assert_awaited_once_with(slug="chat", run_type="chat")
        servers.assert_not_called()

        agent.return_value = SimpleNamespace(agent_config={"mcps": ["notes", "missing"]})
        self.assertEqual(self.client.get(path).json(), ["notes"])
        agent.return_value = SimpleNamespace(agent_config={})
        self.assertEqual(self.client.get(path).json(), ["notes", "search"])
        session = SimpleNamespace(agent_id="chat", config_snapshot={"mcps": ["search"]})
        with patch.object(mentions.AgentSessionRepository, "get_top_level_for_user", new_callable=AsyncMock) as get_session:
            get_session.return_value = session
            self.assertEqual(self.client.get(path + "&thread_id=current").json(), ["search"])
            get_session.assert_awaited_once_with(uid="owner", thread_id="current")
            session.agent_id = "other"
            self.assertEqual(self.client.get(path + "&thread_id=current").status_code, 404)
            get_session.return_value = None
            self.assertEqual(self.client.get(path + "&thread_id=foreign").status_code, 404)
