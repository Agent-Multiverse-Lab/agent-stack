"""在独立的临时工作区执行实际的容器内脚本，覆盖进程组终止与取消先于启动的竞态。"""

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from backend.sandbox.providers.docker.commands import command_args, stop_command
from backend.sandbox.transport import MAX_OUTPUT_BYTES


@unittest.skipUnless(sys.platform == "linux", "容器内脚本使用 Linux /proc 和 waitid")
class DockerCommandTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = SimpleNamespace(execute=self.control)

    def command_id(self):
        identity = uuid4().hex
        self.addCleanup(self.remove_markers, identity)
        return identity

    @staticmethod
    def remove_markers(identity):
        for extension in ("running", "stop"):
            try:
                Path(f"/tmp/.agent-stack-{identity}.{extension}").rmdir()
            except FileNotFoundError:
                pass

    async def invoke(self, args):
        self.assertEqual(args[0], "python3")
        process = await asyncio.create_subprocess_exec(
            sys.executable, *args[1:], cwd=self.root,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        data, _ = await asyncio.wait_for(process.communicate(), timeout=9)
        if len(args) > 5:
            self.assertTrue(data.startswith(args[4].encode()), data[:100])
            data = data[len(args[4]):]
        return SimpleNamespace(output=data, exit_code=process.returncode)

    async def control(self, container_id, args, timeout, *, guard):
        self.assertEqual(container_id, "a" * 64)
        async with guard:
            return await self.invoke(args)

    async def test_cancel_before_start_remains_idempotent(self):
        identity = self.command_id()
        for _ in range(2):
            await stop_command(self.client, "a" * 64, identity)
        result = await self.invoke(command_args(identity, "touch late", 2))
        self.assertEqual(result.exit_code, 143, result.output)
        self.assertFalse((self.root / "late").exists())

    async def test_only_cancelled_group_stops_even_when_command_clears_its_environment(self):
        target, peer = self.command_id(), self.command_id()
        first = asyncio.create_task(self.invoke(command_args(
            target, """exec env -i /bin/bash -c 'trap "" TERM; touch ready; sleep 4; touch late'""", 6,
        )))
        second = asyncio.create_task(self.invoke(command_args(
            peer, "touch peer; until test -e finish; do sleep 0.05; done; printf ok", 6,
        )))
        try:
            async with asyncio.timeout(3):
                while not all((self.root / key).exists() for key in ("ready", "peer")):
                    await asyncio.sleep(0.02)
            await stop_command(self.client, "a" * 64, target)
            self.assertFalse(second.done())
        finally:
            (self.root / "finish").touch()
            stopped, continued = await asyncio.gather(first, second)
        self.assertEqual(stopped.exit_code, 143, stopped.output)
        self.assertEqual((continued.exit_code, continued.output), (0, b"ok"))
        self.assertFalse((self.root / "late").exists())

    async def test_shell_exit_reaps_background_and_retains_real_status(self):
        result = await self.invoke(command_args(
            self.command_id(), "(sleep 0.7; touch late) & printf ok; exit 7", 3,
        ))
        self.assertEqual((result.exit_code, result.output), (7, b"ok"))
        await asyncio.sleep(0.8)
        self.assertFalse((self.root / "late").exists())

    async def test_timeout_and_stdout_budget(self):
        result = await self.invoke(command_args(self.command_id(), "sleep 5", 1))
        self.assertEqual(result.exit_code, 124, result.output)
        result = await self.invoke(command_args(self.command_id(), "head -c 500000 /dev/zero", 3))
        self.assertEqual(result.exit_code, 0, result.output[:100])
        self.assertEqual(len(result.output), MAX_OUTPUT_BYTES + 1)

    async def test_invalid_command_identity_and_unconfirmed_stop_are_errors(self):
        with self.assertRaises(ValueError):
            command_args("../invalid", "true", 1)
        with self.assertRaises(ValueError):
            await stop_command(self.client, "a" * 64, "../invalid")
        # 留下一个未退出的进程组标记，让容器内停止脚本实际耗尽等待时间。
        identity = self.command_id()
        Path(f"/tmp/.agent-stack-{identity}.running").mkdir()
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            await stop_command(self.client, "a" * 64, identity)
        self.assertTrue(Path(f"/tmp/.agent-stack-{identity}.stop").is_dir())
