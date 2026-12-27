"""附件下载与聊天文件另存的 HTTP 契约和文件隔离。"""

import os
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api.dependencies.auth import get_current_user
from backend.api.router.public_v1.agents.capabilities import router as capabilities
from backend.api.router.workspace.sandbox import router as sandbox
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.storage.minio import ATTACHMENT_BUCKET_NAME, MinioStorage
from backend.services.agent_service import attachments as attachment_service
from backend.services.workspace_service.paths import ensure_workspace

FILE_ID = "759b114e-90d6-42d2-a052-bdccaa40c7b6"
DOWNLOAD = f"/files/{FILE_ID}/download"
SAVE = "/sandbox/workspace/save-as"


@skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
class ChatFileTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "save_dir", self.enterContext(tempfile.TemporaryDirectory())))
        self.root = ensure_workspace("alice", "thread")
        self.source = self.root / "outputs" / "report.md"
        self.source.write_text("original")
        self.session = AsyncMock(return_value=object())
        sessions = self.enterContext(patch("backend.services.agent_service.projects.AgentSessionRepository"))
        sessions.return_value.get_agent_session_by_thread_id_for_user = self.session
        self.file = SimpleNamespace(file_name="笔记.md", file_size=4, object_name="save/thread/attachments/file")
        self.attachment = AsyncMock(return_value=self.file)
        attachments = self.enterContext(patch.object(attachment_service, "AttachmentRepository"))
        attachments.return_value.get_attachment_by_file_id_for_user = self.attachment
        self.storage = self.enterContext(patch.object(attachment_service, "get_storage")).return_value
        self.storage.adownload_file = AsyncMock(return_value=b"note")
        app = FastAPI()
        app.include_router(capabilities)
        app.include_router(sandbox)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="alice", id=7)
        app.dependency_overrides[get_db] = lambda: MagicMock()
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url="http://test"))
        self.target = {"thread_id": "thread", "destination": "/workspace", "name": "copy.md"}

    async def test_download_and_save_use_current_owned_object(self):
        response = await self.client.get(DOWNLOAD)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"note")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["content-type"], "application/octet-stream")
        self.assertIn("attachment;", response.headers["content-disposition"])
        self.attachment.assert_awaited_once_with(file_id=FILE_ID, user_id=7)
        self.storage.adownload_file.assert_awaited_once_with(ATTACHMENT_BUCKET_NAME, self.file.object_name, max_bytes=4)
        saved = await self.client.post(SAVE, json={**self.target, "file_id": FILE_ID})
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.json(), {"path": "/workspace/copy.md"})
        self.session.assert_awaited_once_with("thread", "alice")
        self.assertEqual((self.root / "copy.md").read_bytes(), b"note")

    async def test_deny_foreign_session_or_deleted_or_unowned_attachment_before_storage_access(self):
        self.session.return_value = None
        body = {**self.target, "file_id": FILE_ID}
        self.assertEqual((await self.client.post(SAVE, json=body)).status_code, 404)
        self.attachment.assert_not_called()
        self.session.return_value = object()
        self.attachment.return_value = None
        self.assertEqual((await self.client.get(DOWNLOAD)).status_code, 404)
        self.assertEqual((await self.client.post(SAVE, json=body)).status_code, 404)
        self.storage.adownload_file.assert_not_called()
        self.assertFalse((self.root / "copy.md").exists())

    async def test_save_copy_never_replaces_existing_file(self):
        body = {**self.target, "path": "/workspace/outputs/report.md"}
        self.assertEqual((await self.client.post(SAVE, json=body)).status_code, 201)
        self.source.write_text("changed")
        self.assertEqual((await self.client.post(SAVE, json=body)).status_code, 409)
        self.assertEqual((self.root / "copy.md").read_text(), "original")
        self.assertEqual(self.source.read_text(), "changed")

    async def test_reject_ambiguous_sources_traversal_and_links(self):
        (self.root / "link").symlink_to(self.source)
        (self.root / "alias").symlink_to(self.source.parent, target_is_directory=True)
        source = {"path": "/workspace/outputs/report.md"}
        for invalid in (
            {}, {**source, "file_id": FILE_ID}, {**source, "uid": "bob"},
            {"path": "/workspace/link"}, {"path": "/workspace/../private"},
            {**source, "destination": "/workspace/alias"}, {**source, "name": "../file"},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual((await self.client.post(SAVE, json={**self.target, **invalid})).status_code, 422)

    async def test_attachment_read_is_bounded_and_releases_connection(self):
        self.file.file_size = attachment_service.MAX_DOCUMENT_SIZE + 1
        self.assertEqual((await self.client.get(DOWNLOAD)).status_code, 422)
        self.storage.adownload_file.assert_not_called()
        response = self.storage.get_client.return_value.get_object.return_value
        response.read.return_value = b"extra"
        with self.assertRaises(ValueError):
            MinioStorage.download_file(self.storage, "bucket", "key", max_bytes=4)
        response.read.assert_called_once_with(5)
        response.close.assert_called_once()
        response.release_conn.assert_called_once()
