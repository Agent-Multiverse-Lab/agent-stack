"""文件提及经过 HTTP 鉴权，使用真实工作区验证路径边界。"""

import os
from datetime import datetime
from unittest import skipUnless

import httpx
from fastapi import FastAPI

from backend.api.middleware import AuthMiddleware
from backend.api.router import api_router
from backend.infrastructure.database import Agent, AgentSession, User, get_db
from backend.services.extension_service.mcp.models import PersonalMcp
from backend.services.identity_service.auth import create_access_token
from backend.services.workspace_service.filesystem import WorkspaceFiles
from backend.services.workspace_service.paths import ensure_workspace
from test.support.mcp import mcp_servers
from test.support.sqlite import SQLiteChatTestCase, configure_test_auth


class MentionResourcesTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        configure_test_auth(self)
        self.session.add_all([
            AgentSession(uid="user-1", thread_id="chat", title="Previous results", agent_id="leader",
                         config_snapshot={"mcps": ["search"]}),
            AgentSession(uid="user-2", thread_id="other", title="Private results", agent_id="leader"),
        ])
        self.session.commit()
        user = self.session.get(User, 1)
        token = create_access_token(user.id, user.uid, user.email, password_hash=user.password_hash)
        app = FastAPI()
        app.include_router(api_router, prefix="/api")
        app.add_middleware(AuthMiddleware)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test")
        )
        self.client.headers["Authorization"] = f"Bearer {token}"

    async def test_rejects_invalid_query_foreign_sessions_and_missing_login(self):
        for path in ("search", "sessions"):
            result = await self.client.get("/api/mention/" + path, params={"query": "x" * 257})
            self.assertEqual(result.status_code, 422)
        for thread in ("other", "missing"):
            self.assertEqual((await self.search(thread_id=thread)).status_code, 404)
        del self.client.headers["Authorization"]
        for path in ("search", "sessions", "mcps?agent_id=leader"):
            self.assertEqual((await self.client.get("/api/mention/" + path)).status_code, 401)
        self.assertFalse((self.root / "workspaces" / "user-1").exists())

    async def test_title_search_limits_results_and_hides_private_fields(self):
        path = "/api/mention/sessions"
        self.session.add_all([
            AgentSession(uid="user-1", thread_id=f"old-{i}", title=f"Other {i}", agent_id="leader")
            for i in range(10)
        ])
        self.session.commit()
        [row] = (await self.client.get(path, params={"query": " results "})).json()
        self.assertEqual(set(row), {"thread_id", "title", "updated_at"})
        self.assertEqual((row["thread_id"], row["title"]), ("chat", "Previous results"))
        self.assertIsNotNone(datetime.fromisoformat(row["updated_at"]))
        self.assertEqual(len((await self.client.get(path)).json()), 10)

    async def test_mcp_candidates_respect_enabled_agent_and_session_snapshot(self):
        self.enterContext(mcp_servers("notes", "search"))
        PersonalMcp.__table__.create(self.db.get_bind())
        agent = self.session.query(Agent).filter_by(slug="leader").one()
        path = "/api/mention/mcps?agent_id=leader"
        agent.enabled = False
        self.session.commit()
        self.assertEqual((await self.client.get(path)).status_code, 404)
        agent.enabled = True
        agent.agent_config = {"mcps": ["notes", "missing"]}
        self.session.commit()
        self.assertEqual((await self.client.get(path)).json(), ["notes"])
        # 会话只选了 search，角色已撤销该服务，交集为空时不能放开全部。
        self.assertEqual((await self.client.get(path + "&thread_id=chat")).json(), [])
        self.assertEqual((await self.client.get(path + "&thread_id=other")).status_code, 404)
        self.assertEqual((await self.client.get("/api/mention/mcps?agent_id=other&thread_id=chat")).status_code, 404)
        agent.agent_config = {}
        self.session.commit()
        self.assertEqual((await self.client.get(path)).json(), ["notes", "search"])
        self.assertEqual((await self.client.get(path + "&thread_id=chat")).json(), ["search"])

    async def search(self, **params):
        return await self.client.get("/api/mention/search", params=params)

    @skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
    async def test_new_chat_reads_only_the_existing_user_workspace(self):
        (ensure_workspace("user-2", "other") / "report").touch()
        result = await self.search(query="report")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), [])
        self.assertFalse((self.root / "workspaces" / "user-1").exists())
        self.assertEqual(result.headers["cache-control"], "no-store")

    @skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
    async def test_search_ranks_names_before_paths_and_returns_virtual_paths_only(self):
        root = ensure_workspace("user-1", "chat")
        (root / "report").mkdir()
        (root / "report" / "预算 明细.csv").write_text("private")
        (root / "Report.md").touch()
        (root / "oldReport").touch()
        result = await self.search(thread_id="chat", query=" REPORT ")
        self.assertEqual([entry["name"] for entry in result.json()], ["report", "Report.md", "oldReport", "预算 明细.csv"])
        self.assertEqual(result.json()[0], {"name": "report", "path": "/workspace/report/", "is_dir": True})
        nested = await self.search(query="/workspace/report/预算")
        self.assertEqual(nested.json(), [
            {"name": "预算 明细.csv", "path": "/workspace/report/预算 明细.csv", "is_dir": False},
        ])
        self.assertNotIn("预算", (await self.search()).text)

    @skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
    async def test_ignored_directories_and_unsafe_files_are_excluded(self):
        root = ensure_workspace("user-1", "chat")
        for name in (".git", "node_modules", "build", "venv", "__pycache__"):
            (root / name).mkdir()
            (root / name / "secret").touch()
        (root / ".secret").touch()
        other = ensure_workspace("user-2", "other")
        (other / "secret").touch()
        (root / "secret-dir").symlink_to(other, target_is_directory=True)
        (root / "secret-link").symlink_to(other / "secret")
        os.mkfifo(root / "secret-pipe")
        self.assertEqual((await self.search(query="secret")).json(), [])

    @skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
    async def test_result_and_scan_budgets(self):
        root = ensure_workspace("user-1", "chat")
        for index in range(60):
            (root / f"file-{index:02}").touch()
        rows = (await self.search(query="file")).json()
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["name"], "file-00")
        entries = WorkspaceFiles(root).walk_visible(exclude_dirs=frozenset(), max_depth=2, max_entries=3)
        self.assertEqual(len(list(entries)), 3)
