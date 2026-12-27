"""文件提及经过 HTTP 鉴权，使用真实工作区验证路径边界。"""

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI

from backend.api.dependencies.auth import get_current_user
from backend.api.router import api_router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.services.workspace_service import mentions as mention_file_service
from backend.services.workspace_service.filesystem import WorkspaceFiles
from backend.services.workspace_service.paths import ensure_workspace


@skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
class MentionFilesTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.save = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.save)))
        self.owner = AsyncMock(return_value=object())
        repository = self.enterContext(patch("backend.services.agent_service.projects.AgentSessionRepository"))
        repository.return_value.get_agent_session_by_thread_id_for_user = self.owner
        self.app = FastAPI()
        self.app.include_router(api_router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: MagicMock()
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="alice")
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url="http://test")
        )

    async def search(self, **params):
        return await self.client.get("/api/mention/search", params=params)

    async def test_new_chat_reads_only_the_existing_user_workspace(self):
        (ensure_workspace("bob", "other") / "report").touch()
        result = await self.search(query="report")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), [])
        self.assertFalse((self.save / "workspaces" / "alice").exists())
        self.owner.assert_not_awaited()
        self.assertEqual(result.headers["cache-control"], "no-store")

    async def test_rejects_missing_login_unknown_thread_and_invalid_input(self):
        self.owner.return_value = None
        with patch.object(mention_file_service, "workspace_paths") as paths:
            self.assertEqual((await self.search(thread_id="other")).status_code, 404)
            self.owner.assert_awaited_once_with("other", "alice")
            self.assertEqual((await self.search(query="x" * 257)).status_code, 422)
            del self.app.dependency_overrides[get_current_user]
            self.assertEqual((await self.search()).status_code, 401)
            paths.assert_not_called()

    async def test_search_ranks_names_before_paths_and_returns_virtual_paths_only(self):
        root = ensure_workspace("alice", "chat")
        (root / "report").mkdir()
        (root / "report" / "预算 明细.csv").write_text("private")
        (root / "Report.md").touch()
        (root / "oldReport").touch()
        result = await self.search(thread_id="chat", query=" REPORT ")
        self.owner.assert_awaited_once_with("chat", "alice")
        self.assertEqual([entry["name"] for entry in result.json()], ["report", "Report.md", "oldReport", "预算 明细.csv"])
        self.assertEqual(result.json()[0], {"name": "report", "path": "/workspace/report/", "is_dir": True})
        nested = await self.search(query="/workspace/report/预算")
        self.assertEqual(nested.json(), [
            {"name": "预算 明细.csv", "path": "/workspace/report/预算 明细.csv", "is_dir": False},
        ])
        self.assertNotIn("预算", (await self.search()).text)

    async def test_ignored_directories_and_unsafe_files_are_excluded(self):
        root = ensure_workspace("alice", "chat")
        for name in (".git", "node_modules", "build", "venv", "__pycache__"):
            (root / name).mkdir()
            (root / name / "secret").touch()
        (root / ".secret").touch()
        other = ensure_workspace("bob", "other")
        (other / "secret").touch()
        (root / "secret-dir").symlink_to(other, target_is_directory=True)
        (root / "secret-link").symlink_to(other / "secret")
        os.mkfifo(root / "secret-pipe")
        self.assertEqual((await self.search(query="secret")).json(), [])

    async def test_result_and_scan_budgets(self):
        root = ensure_workspace("alice", "chat")
        for index in range(60):
            (root / f"file-{index:02}").touch()
        rows = (await self.search(query="file")).json()
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["name"], "file-00")
        entries = WorkspaceFiles(root).walk_visible(exclude_dirs=frozenset(), max_depth=2, max_entries=3)
        self.assertEqual(len(list(entries)), 3)
