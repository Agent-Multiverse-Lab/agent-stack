"""Agent 路由在本地访问文件，只把命令投给独立沙箱服务。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepagents.backends.protocol import ExecuteResponse
from deepagents.middleware.filesystem import supports_execution

from backend.configs import config
from backend.services.agent_service.backends.composite_backend import (
    ROUTE_MEMORY,
    ROUTE_SKILL,
    ROUTE_WORKSPACE,
    create_composite_backend,
    create_custom_filesystem_middleware,
)
from backend.services.agent_service.backends.sandbox import SandboxServiceBackend
from backend.services.agent_service.base_context import BaseContext


class CompositeBackendTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.root)))
        self.context = BaseContext(uid="user-1", thread_id="thread-1", run_id="run-1")
        self.skill = self.root / "skills" / "example" / "SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_text("demo skill", encoding="utf-8")

    def test_filesystem_middleware_reuses_all_virtual_routes(self):
        backend = create_composite_backend(self.context)
        middleware = create_custom_filesystem_middleware(context=self.context, backend=backend)
        self.assertIs(middleware.backend, backend)
        self.assertEqual(set(backend.routes), {ROUTE_SKILL, ROUTE_MEMORY, ROUTE_WORKSPACE})
        self.assertEqual(backend.artifacts_root, "/workspace/outputs")
        self.assertTrue(supports_execution(backend))

    async def test_local_files_are_shared_without_dispatching_commands_or_granting_child_memory(self):
        with (
            patch.object(SandboxServiceBackend, "execute", side_effect=AssertionError("unexpected sync command")),
            patch.object(SandboxServiceBackend, "aexecute", side_effect=AssertionError("unexpected async command")),
        ):
            parent = create_composite_backend(self.context)
            child = create_custom_filesystem_middleware(
                context=BaseContext(uid="user-1", thread_id="thread-2", run_id="run-2")
            ).backend
            self.assertEqual(set(child.routes), {ROUTE_WORKSPACE, ROUTE_SKILL})
            self.assertEqual({f["path"] for f in (await child.als("/")).entries}, {ROUTE_SKILL, ROUTE_WORKSPACE})
            self.assertTrue(child.default.id)
            path = "/workspace/outputs/example.txt"
            self.assertIsNone(parent.write(path, "example").error)
            self.assertEqual((await child.aread(path)).file_data["content"], "example")
            self.assertIsNone((await child.aedit(path, "example", "updated")).error)
            self.assertEqual(parent.read(path).file_data["content"], "updated")
            self.assertTrue(parent.grep("updated", "/workspace").matches)
            self.assertTrue((await child.aglob("**/*.txt", "/workspace")).matches)
            self.assertIsNone(parent.write("/memory/private", "private").error)
            self.assertTrue((await child.aread("/memory/private")).error)
            self.assertTrue(parent.read("/unrouted/private").error)
            self.assertTrue(child.write("/unrouted/example", "outside").error)

    async def test_binary_transfers_cannot_cross_user_roots_or_follow_external_links(self):
        first = create_composite_backend(self.context)
        second = create_composite_backend(BaseContext(uid="user-2", thread_id="thread-2", run_id="run-2"))
        path = "/workspace/report.bin"
        self.assertIsNone((await first.aupload_files([(path, b"private")]))[0].error)
        self.assertEqual((await first.adownload_files([path]))[0].content, b"private")
        self.assertEqual((await second.adownload_files([path]))[0].error, "file_not_found")
        second_root = self.root / "workspaces" / "user-2"
        (second_root / "link").symlink_to(second_root.parent / "user-1", target_is_directory=True)
        for denied in ("/workspace/link/report.bin", "/workspace/../user-1/report.bin", str(self.skill)):
            with self.subTest(path=denied):
                self.assertTrue((await second.adownload_files([denied]))[0].error)
                self.assertTrue((await second.aupload_files([(denied, b"replacement")]))[0].error)
        self.assertEqual(first.download_files([path])[0].content, b"private")

    @unittest.skipUnless(os.name == "posix", "需要 POSIX 目录描述符")
    def test_workspace_rejects_links_even_when_parent_changes_during_open(self):
        backend = create_composite_backend(self.context)
        root = self.root / "workspaces" / self.context.uid
        original_open = os.open
        operations = {
            "read": lambda path: backend.read(path),
            "download": lambda path: backend.download_files([path])[0],
            "edit": lambda path: backend.edit(path, "shared", "changed"),
            "upload": lambda path: backend.upload_files([(path, b"changed")])[0],
            "write": lambda path: backend.write(path, "changed"),
        }
        for timing in ("before", "during"):
            for name, operation in operations.items():
                with self.subTest(timing=timing, operation=name):
                    directory = root / f"{timing}-{name}"
                    other = root.parent / f"other-{timing}-{name}"
                    other.mkdir()
                    (other / "data").write_bytes(b"shared private")
                    directory.mkdir()
                    (directory / "data").write_bytes(b"shared local")
                    target = "new" if name == "write" else "data"

                    def swap():
                        directory.rename(directory.with_suffix(".old"))
                        directory.symlink_to(other, target_is_directory=True)

                    def swap_at_open(path, *args, **kwargs):
                        # 在校验之后、打开目录或目标文件之前交换路径，不依赖线程调度。
                        if Path(path).name in (directory.name, target) and not directory.is_symlink():
                            swap()
                        return original_open(path, *args, **kwargs)

                    if timing == "before":
                        swap()
                    with patch("os.open", swap_at_open):
                        result = operation(f"/workspace/{directory.name}/{target}")
                    self.assertTrue(directory.is_symlink())
                    self.assertNotIn("private", repr(result))
                    self.assertNotIn(str(self.root), repr(result))
                    self.assertEqual((other / "data").read_bytes(), b"shared private")
                    self.assertFalse((other / "new").exists())
                    if timing == "before":
                        self.assertTrue(result.error)

    @unittest.skipUnless(os.name == "posix", "需要 POSIX FIFO")
    def test_workspace_transfers_reject_fifo_without_waiting_for_a_peer(self):
        backend = create_composite_backend(self.context)
        os.mkfifo(self.root / "workspaces" / self.context.uid / "pipe")
        original_open = os.open

        def guarded_open(path, flags, *args, **kwargs):
            if Path(path).name == "pipe":
                self.assertTrue(flags & os.O_NONBLOCK, "阻止在 FIFO 上无限等待")
            return original_open(path, flags, *args, **kwargs)

        with patch("os.open", guarded_open):
            with self.subTest(operation="download"):
                self.assertTrue(backend.download_files(["/workspace/pipe"])[0].error)
            with self.subTest(operation="upload"):
                self.assertTrue(backend.upload_files([("/workspace/pipe", b"bad")])[0].error)

    def test_nested_files_and_search_ignore_symlinks(self):
        backend = create_composite_backend(self.context, include_memory=False)
        path = "/workspace/nested/deep/text.md"
        self.assertIsNone(backend.write(path, "original").error)
        self.assertIsNone(backend.edit(path, "original", "updated").error)
        self.assertEqual(backend.read(path).file_data["content"], "updated")
        binary = "/workspace/nested/other/report.bin"
        self.assertIsNone(backend.upload_files([(binary, b"\x00data")])[0].error)
        self.assertEqual(backend.download_files([binary])[0].content, b"\x00data")
        root = self.root / "workspaces" / self.context.uid
        (root / "nested/deep/link.md").symlink_to(self.skill)
        (root / "nested/deep/linkdir").symlink_to(self.skill.parent, target_is_directory=True)
        self.assertEqual([f["path"] for f in backend.ls("/workspace/nested/deep").entries], [path])
        self.assertEqual([f["path"] for f in backend.glob("**/*.md", "/workspace").matches], [path])
        self.assertEqual([f["path"] for f in backend.grep("updated", "/workspace").matches], [path])
        self.assertFalse(backend.grep("demo skill", "/workspace").matches)

    def test_workspace_preserves_file_protocol_and_newlines(self):
        backend = create_composite_backend(self.context, include_memory=False)
        path = "/workspace/nested/report.txt"
        self.assertIsNone(backend.write(path, "one\r\ntwo\r\ntwo").error)
        self.assertTrue(backend.write(path, "overwrite").error)
        self.assertEqual(backend.read(path, offset=1, limit=1).file_data["content"], "two\n")
        self.assertTrue(backend.edit(path, "two", "2").error)
        self.assertEqual(backend.edit(path, "two", "2", replace_all=True).occurrences, 2)
        self.assertEqual(backend.download_files([path])[0].content, b"one\r\n2\r\n2")
        self.assertEqual([m["line"] for m in backend.grep("2", path).matches], [2, 3])
        self.assertFalse(backend.grep("2", "/workspace", glob="*.md").matches)
        self.assertEqual([m["path"] for m in backend.glob("*.txt", "/workspace").matches], [path])
        image = "/workspace/photo.png"
        self.assertIsNone(backend.upload_files([(image, b"\x00\xff")])[0].error)
        self.assertEqual(backend.read(image).file_data, {"content": "AP8=", "encoding": "base64"})

    async def test_skills_are_read_only_for_text_and_binary_operations(self):
        backend = create_composite_backend(self.context)
        path = "/skill/example/SKILL.md"
        self.assertEqual(backend.read(path).file_data["content"], "demo skill")
        self.assertTrue(backend.write("/skill/new.md", "new").error)
        self.assertTrue((await backend.aedit(path, "demo", "changed")).error)
        self.assertEqual((await backend.aupload_files([(path, b"replaced")]))[0].error, "permission_denied")
        self.assertEqual(self.skill.read_text(encoding="utf-8"), "demo skill")

    async def test_execute_routes_to_runner_once_and_preserves_timeout(self):
        backend = create_composite_backend(self.context)
        response = ExecuteResponse(output="done", exit_code=0)
        with patch.object(backend.default, "aexecute", return_value=response) as execute:
            self.assertIs(await backend.aexecute("pwd", timeout=12), response)
            execute.assert_awaited_once_with("pwd", timeout=12)


if __name__ == "__main__":
    unittest.main()
