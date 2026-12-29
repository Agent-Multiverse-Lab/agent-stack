"""个人工作区上传与递归删除，覆盖真实 multipart、内存 SQLite 与临时目录。"""

import os
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.workspace.sandbox import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import AgentSession, Project, User
from backend.services.workspace_service import filesystem
from backend.services.workspace_service.paths import ensure_workspace
from test.support.sqlite import AsyncSessionAdapter


@skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
class WorkspaceFoldersTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "save_dir", self.enterContext(tempfile.TemporaryDirectory())))
        self.root = ensure_workspace("alice", "personal")
        self.other = ensure_workspace("bob", "personal")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (User, Project, AgentSession):
            model.__table__.create(engine)
        self.session = self.enterContext(Session(engine))
        self.session.add(User(uid="alice", email="alice@example.test", password_hash="unused"))
        self.session.flush()
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="alice")
        app.dependency_overrides[get_db] = lambda: AsyncSessionAdapter(self.session)
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url="http://test/sandbox/workspace/"))

    async def upload(self, relative, *, path="/workspace", thread="@personal", content=b"hello"):
        data = {"thread_id": thread, "path": path}
        if relative is not None:
            data["relative_path"] = relative
        return await self.client.post("upload", data=data, files={"file": ("file.txt", content)})

    async def delete(self, path):
        return await self.client.delete("directory", params={"path": path})

    async def test_personal_upload_preserves_subfolders_without_overwrite(self):
        (self.root / "docs").mkdir()
        for folder in ("资料/a", "资料/b"):
            response = await self.upload(f"{folder}/file.txt", path="/workspace/docs")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["path"], f"/workspace/docs/{folder}/file.txt")
            conflict = await self.upload(f"{folder}/file.txt", path="/workspace/docs", content=b"overwrite")
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual((self.root / "docs" / folder / "file.txt").read_bytes(), b"hello")
        self.assertFalse((self.other / "docs").exists())
        self.assertEqual((await self.upload("file.txt")).status_code, 200)
        self.assertEqual((await self.upload("file.txt")).status_code, 409)
        self.assertEqual((await self.upload(None, content=b"legacy")).status_code, 200)
        self.assertEqual((self.root / "file.txt").read_bytes(), b"legacy")

    async def test_invalid_upload_path_is_rejected_before_writing(self):
        for path in (
            "", "/file.txt", "C:/file.txt", "folder//file.txt", "folder/./file.txt", "folder/../file.txt",
            "folder\\file.txt", "folder /file.txt", "folder/other.txt", "folder/\x00/file.txt",
            "x/" * 64 + "file.txt", "文" * 86 + "/file.txt", ("x" * 255 + "/") * 16 + "file.txt",
        ):
            with self.subTest(path=path):
                self.assertEqual((await self.upload(path)).status_code, 422)
        self.assertEqual((await self.upload("folder/file.txt", thread="session")).status_code, 422)
        self.assertEqual((await self.upload("folder/file.txt", path="/workspace/missing")).status_code, 404)
        with patch.object(filesystem, "MAX_ARTIFACT_DOWNLOAD_BYTES", 3):
            self.assertEqual((await self.upload("folder/file.txt")).status_code, 422)
        self.assertEqual(list(self.root.iterdir()), [self.root / "outputs"])

    async def test_delete_rejects_link_and_reserved_targets_and_never_follows_children(self):
        (self.other / "secret").write_text("protected")
        (self.root / "link").symlink_to(self.other)
        (self.root / "regular").touch()
        for path in ("", "/.", "/outputs/", "/../bob", "/regular", "/link", "/link/subdir"):
            with self.subTest(path=path):
                self.assertEqual((await self.delete("/workspace" + path)).status_code, 422)
        self.assertEqual((await self.upload("link/file.txt")).status_code, 422)
        self.assertFalse((self.other / "file.txt").exists())
        folder = self.root / "docs"
        self.assertEqual((await self.upload("docs/sub/file.txt")).status_code, 200)
        (folder / "redirect").symlink_to(self.other)
        self.assertEqual((await self.delete("/workspace/docs")).status_code, 204)
        self.assertFalse(folder.exists())
        self.assertEqual((self.other / "secret").read_text(), "protected")
        missing = await self.delete("/workspace/docs")
        self.assertEqual(missing.status_code, 404)
        self.assertNotIn(str(self.root), missing.text)

    async def test_directory_deletion_checks_active_bindings_by_owner_and_path_segment(self):
        self.session.add_all([
            Project(uid="alice", project_id="p1", name="", selection_status="implicit", workdir_path="project/sub"),
            Project(uid="bob", project_id="p2", name="foreign", workdir_path="pro%/sub"),
            AgentSession(uid="alice", thread_id="t", agent_id="leader", title="active", workdir_path="thread/sub"),
        ])
        self.session.flush()
        for name in ("project", "thread", "pro%", "pro", "thread2"):
            (self.root / name / "sub").mkdir(parents=True)
        for name in ("project", "project/sub", "thread", "thread/sub"):
            self.assertEqual((await self.delete("/workspace/" + name)).status_code, 409)
            self.assertTrue((self.root / name).exists())
        for name in ("pro%", "pro", "thread2"):
            self.assertEqual((await self.delete("/workspace/" + name)).status_code, 204)

    async def test_oversized_tree_rejected_before_deletion(self):
        self.assertEqual((await self.upload("docs/sub/file.txt")).status_code, 200)
        with patch.object(filesystem, "MAX_DELETE_ENTRIES", 1):
            self.assertEqual((await self.delete("/workspace/docs")).status_code, 422)
        with patch.object(filesystem, "MAX_FOLDER_DEPTH", 1):
            self.assertEqual((await self.delete("/workspace/docs")).status_code, 422)
        self.assertEqual((self.root / "docs/sub/file.txt").read_bytes(), b"hello")
