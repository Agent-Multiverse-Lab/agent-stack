"""工作区 HTTP 服务对真实用户目录的访问不依赖运行中的沙箱。"""

import asyncio
import os
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, patch

from backend.configs import config
from backend.services.agent_service.backends.composite_backend import create_composite_backend
from backend.services.agent_service.base_context import BaseContext
from backend.services.workspace_service import files as service
from backend.services.workspace_service import filesystem
from backend.services.workspace_service.paths import ensure_workspace


@skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
class SandboxWorkspaceServiceTest(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.save = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.save)))
        self.owner = AsyncMock(return_value=object())
        repository = self.enterContext(patch("backend.services.agent_service.projects.AgentSessionRepository"))
        repository.return_value.get_agent_session_by_thread_id_for_user = self.owner
        self.args = dict(db=MagicMock(), uid="alice", thread_id="thread")
        self.root = ensure_workspace("alice", "thread")
        self.path = "/workspace/report.txt"
        self.report = self.root / "report.txt"

    async def test_ownership_is_checked_before_any_disk_access(self) -> None:
        self.owner.return_value = None
        with patch.object(service, "ensure_workspace") as ensure:
            for operation, kwargs in [
                (service.list_workspace, {}),
                (service.read_workspace_file, {}),
                (service.download_workspace_file, {}),
                (service.upload_workspace_file, {"filename": "new", "content": b"data"}),
                (service.mutate_workspace_file, {"operation": "delete"}),
                (service.mutate_workspace_file, {"operation": "rename", "name": "new"}),
                (service.mutate_workspace_file, {"operation": "write", "content": "new", "previous_content": "old"}),
            ]:
                with self.subTest(operation=operation.__name__, kwargs=kwargs), self.assertRaises(LookupError):
                    await operation(**self.args, path=self.path, **kwargs)
            ensure.assert_not_called()

    async def test_files_are_shared_by_user_and_isolated_between_users(self) -> None:
        folder = self.root / "docs"
        folder.mkdir()
        (folder / "images").mkdir()
        result = await service.upload_workspace_file(**self.args, path="/workspace/docs", filename="result.json", content=b'{"a":1}')
        self.assertEqual(result.path, "/workspace/docs/result.json")
        self.assertEqual(result.file_type, "data")
        self.assertEqual(result.size, 7)
        os.utime(folder / "result.json", (0, 0))
        other_thread = self.args | {"thread_id": " second "}
        listing = await service.list_workspace(**other_thread, path="/workspace/docs/")
        self.owner.assert_awaited_with("second", "alice")
        self.assertEqual(listing.thread_id, "second")
        self.assertEqual(listing.sandbox_id, "workspace:alice")
        self.assertEqual([e.name for e in listing.entries], ["images", "result.json"])
        self.assertEqual(listing.entries[1].modified_at, "1970-01-01T00:00:00+00:00")
        self.assertEqual(await service.download_workspace_file(**other_thread, path=result.path), (b'{"a":1}', "result.json"))
        with self.assertRaises(FileNotFoundError):
            await service.download_workspace_file(**(self.args | {"uid": "bob"}), path=result.path)

    async def test_outputs_file_does_not_block_other_threads_or_its_own_repair(self) -> None:
        outputs = self.root / "outputs"
        outputs.rmdir()
        outputs.write_bytes(b"keep me")
        other = self.args | {"thread_id": "other"}
        create_composite_backend(BaseContext(uid="alice", thread_id="other", run_id="run"))
        listing = await service.list_workspace(**other, path="/workspace")
        self.assertEqual([(e.name, e.kind) for e in listing.entries], [("outputs", "file")])
        await service.mutate_workspace_file(**other, path="/workspace/outputs", operation="rename", name="saved.txt")
        self.assertEqual((self.root / "saved.txt").read_bytes(), b"keep me")
        # 多个会话同时进入时，只需其中一个成功创建目录。
        roots = await asyncio.gather(*(asyncio.to_thread(ensure_workspace, "alice", f"t{i}") for i in range(8)))
        self.assertEqual(roots, [self.root] * 8)
        self.assertTrue(outputs.is_dir())

    async def test_outputs_link_does_not_block_unrelated_files_or_expose_its_target(self) -> None:
        outputs = self.root / "outputs"
        outputs.rmdir()
        outside = self.save / "private"
        outside.mkdir()
        (outside / "secret").write_bytes(b"private")
        outputs.symlink_to(outside, target_is_directory=True)
        self.report.write_bytes(b"normal")
        create_composite_backend(BaseContext(uid="alice", thread_id="other", run_id="run"))
        listing = await service.list_workspace(**self.args, path="/workspace")
        self.assertEqual([e.name for e in listing.entries], ["report.txt"])
        self.assertEqual(await service.download_workspace_file(**self.args, path=self.path), (b"normal", "report.txt"))
        with self.assertRaises(ValueError):
            await service.download_workspace_file(**self.args, path="/workspace/outputs/secret")
        with self.assertRaises(ValueError):
            await service.upload_workspace_file(**self.args, path="/workspace/outputs", filename="secret", content=b"changed")
        self.assertTrue(outputs.is_symlink())
        self.assertEqual((outside / "secret").read_bytes(), b"private")

    async def test_edit_preserves_crlf_permissions_and_detects_stale_content(self) -> None:
        self.report.write_bytes("原文\r\n".encode())
        self.report.chmod(0o750)
        result = await service.read_workspace_file(**self.args, path=self.path, editable=True)
        self.assertEqual(result.content, "原文\r\n")
        self.assertFalse(result.truncated)
        save = self.args | dict(operation="write", path=self.path, previous_content=result.content)
        await service.mutate_workspace_file(**save, content="修改\n")
        self.assertEqual(self.report.read_bytes(), "修改\r\n".encode())
        self.assertEqual(self.report.stat().st_mode & 0o777, 0o750)
        with self.assertRaises(FileExistsError):
            await service.mutate_workspace_file(**save, content="旧版本")
        self.assertEqual(self.report.read_bytes(), "修改\r\n".encode())

    async def test_empty_and_large_editor_payload(self) -> None:
        self.report.touch()
        content = "文" * 180_000
        await service.mutate_workspace_file(**self.args, path=self.path, operation="write", previous_content="", content=content)
        self.assertEqual(self.report.read_text(encoding="utf-8"), content)
        with self.assertRaises(ValueError):
            await service.mutate_workspace_file(**self.args, path=self.path, operation="write", previous_content=content, content="a" * 200_001)

    async def test_preview_bounds_lines_and_characters(self) -> None:
        self.report.write_text("line\n" * 2001)
        preview = await service.read_workspace_file(**self.args, path=self.path)
        self.assertTrue(preview.truncated)
        self.assertEqual(preview.content, "line\n" * 2000)
        self.report.write_text("字" * 200_001, encoding="utf-8")
        preview = await service.read_workspace_file(**self.args, path=self.path, editable=True)
        self.assertTrue(preview.truncated)
        self.assertEqual(len(preview.content), 200_000)

    async def test_binary_download_upload_and_limits(self) -> None:
        for content in (b"text\x00binary", b"\xff"):
            await service.upload_workspace_file(**self.args, path="/workspace", filename=self.report.name, content=content)
            with self.assertRaisesRegex(ValueError, "UTF-8 text"):
                await service.read_workspace_file(**self.args, path=self.path)
            self.assertEqual(await service.download_workspace_file(**self.args, path=self.path), (content, self.report.name))
        with patch.object(filesystem, "MAX_ARTIFACT_DOWNLOAD_BYTES", 2):
            with self.assertRaises(ValueError):
                await service.upload_workspace_file(**self.args, path="/workspace", filename=self.report.name, content=b"too large")
            self.assertEqual(self.report.read_bytes(), b"\xff")
            self.report.write_bytes(b"123")
            with self.assertRaises(ValueError):
                await service.download_workspace_file(**self.args, path=self.path)

    async def test_rename_conflict_and_delete(self) -> None:
        self.report.write_text("Source")
        target = self.root / "target.txt"
        target.write_text("Target")
        with self.assertRaises(FileExistsError):
            await service.mutate_workspace_file(**self.args, operation="rename", path=self.path, name=target.name)
        self.assertEqual(target.read_text(), "Target")
        new_path = await service.mutate_workspace_file(**self.args, operation="rename", path=self.path, name="new.txt")
        self.assertEqual(new_path, "/workspace/new.txt")
        self.assertFalse(self.report.exists())
        self.assertEqual((self.root / "new.txt").read_text(), "Source")
        await service.mutate_workspace_file(**self.args, operation="delete", path=new_path)
        self.assertFalse((self.root / "new.txt").exists())
        self.assertTrue(target.exists())

    async def test_rejects_traversal_invalid_names_and_directories(self) -> None:
        for path in ("/uploads", "/workspace/../bob/file", "/workspace/folder/../file", "/workspace/\x00"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await service.list_workspace(**self.args, path=path)
        for name in ("../evil", "..", "sub\\evil", "a\x00"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await service.upload_workspace_file(**self.args, path="/workspace", filename=name, content=b"")
            with self.assertRaises(ValueError):
                await service.mutate_workspace_file(**self.args, path=self.path, operation="rename", name=name)
        with self.assertRaises(ValueError):
            await service.mutate_workspace_file(**self.args, path="/workspace/outputs", operation="delete")
        self.assertTrue((self.root / "outputs").is_dir())

    @skipUnless(hasattr(os, "O_PATH"), "Requires Linux search-only directory descriptors")
    async def test_workspace_below_search_only_parent(self) -> None:
        self.report.write_bytes(b"preserved")
        alias = self.save / "alias"
        alias.symlink_to(self.root.parent, target_is_directory=True)
        self.addCleanup(self.save.chmod, 0o700)
        self.save.chmod(0o100)
        listing = await service.list_workspace(**self.args, path="/workspace")
        self.assertIn("report.txt", [item.name for item in listing.entries])
        self.assertEqual(await service.download_workspace_file(**self.args, path=self.path), (b"preserved", "report.txt"))
        await service.upload_workspace_file(**self.args, path="/workspace", filename="new.txt", content=b"new")
        self.assertEqual((self.root / "new.txt").read_bytes(), b"new")
        with self.assertRaises(ValueError):
            filesystem.WorkspaceFiles(alias / self.root.name).download(self.path)

    async def test_symlinks_and_fifos_are_not_workspace_files(self) -> None:
        secret = self.save / "secret"
        secret.write_text("private")
        self.report.symlink_to(secret)
        (self.root / "linked").symlink_to(self.save, target_is_directory=True)
        os.mkfifo(self.root / "pipe")
        listing = await service.list_workspace(**self.args, path="/workspace")
        self.assertEqual([e.name for e in listing.entries], ["outputs"])
        for path in (self.path, "/workspace/linked/secret", "/workspace/pipe"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await service.download_workspace_file(**self.args, path=path)
            with self.assertRaises(ValueError):
                await service.mutate_workspace_file(**self.args, path=path, operation="delete")
            with self.assertRaises(ValueError):
                await service.upload_workspace_file(**self.args, path=os.path.dirname(path), filename=os.path.basename(path), content=b"replacement")
        self.assertEqual(secret.read_text(), "private")

    async def test_parent_replaced_after_open_cannot_redirect_access(self) -> None:
        folder = self.root / "docs"
        folder.mkdir()
        (folder / "file").write_bytes(b"original")
        (self.save / "file").write_bytes(b"private")
        real_open = os.open

        def replace_parent(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if path == "docs":
                folder.rename(self.root / "moved")
                folder.symlink_to(self.save, target_is_directory=True)
            return fd

        with patch.object(os, "open", side_effect=replace_parent):
            data, _ = await service.download_workspace_file(**self.args, path="/workspace/docs/file")
        self.assertEqual(data, b"original")
