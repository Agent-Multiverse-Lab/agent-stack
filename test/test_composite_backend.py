"""Agent 路由在本地访问文件，只把命令投给独立沙箱服务。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deepagents.backends.protocol import ExecuteResponse
from deepagents.middleware.filesystem import supports_execution

from src.agents.backends.composite_backend import (
    ROUTE_MEMORY,
    ROUTE_SKILL,
    ROUTE_WORKSPACE,
    create_composite_backend,
    create_custom_filesystem_middleware,
)
from src.agents.backends.sandbox import SandboxServiceBackend
from src.agents.base_context import BaseContext
from src.configs import config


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
