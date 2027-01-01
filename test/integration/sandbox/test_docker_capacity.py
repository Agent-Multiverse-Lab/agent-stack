"""Docker 容量由受管容器清单决定，复用同一 Run 不另占名额。"""

import asyncio
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from backend.configs import config
from backend.sandbox.providers.docker.client import DockerClient
from backend.sandbox.providers.docker.provider import DockerCapacityError, DockerProvider
from test.integration.services.test_sandbox_docker import Engine


class DockerCapacityTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(self.root)))
        self.enterContext(patch.object(config, "sandbox_container_max_containers", 1))
        self.engine = Engine()
        self.client = DockerClient("/test.sock", transport=httpx.MockTransport(self.engine.handle))
        self.provider = DockerProvider(client=self.client)
        self.addAsyncCleanup(self.provider.shutdown_async)

    async def reserve(self, run_id):
        async with self.provider.prepare(
            "alice", "thread", run_id=run_id, skill_root=self.root / "skills", command="pwd", timeout=10, command_id="a" * 32, owner="worker"
        ) as launch:
            return launch.container_id

    def test_limits_must_be_positive(self):
        for field in ("sandbox_container_max_containers", "sandbox_container_max_execs"):
            with self.subTest(field=field), self.assertRaises(ValidationError) as error:
                type(config)(**{field: 0})
            self.assertIn((field,), [item["loc"] for item in error.exception.errors()])

    async def test_capacity_counts_created_running_and_exited_until_release(self):
        cid = await self.reserve("r1")
        for status in ("created", "running", "exited"):
            with self.subTest(status=status):
                self.engine.containers[cid]["State"]["Status"] = status
                with self.assertRaises(DockerCapacityError):
                    await self.reserve("r2")
                if status != "exited":
                    self.assertEqual(await self.reserve("r1"), cid)
        await self.provider.release("r1", container_id=cid, owner="worker")
        self.assertNotEqual(await self.reserve("r2"), cid)

    async def test_unrelated_container_does_not_consume_capacity(self):
        self.engine.create("other-service", {"HostConfig": {"Mounts": []}, "Labels": {}})
        cid = await self.reserve("r1")
        self.assertEqual(await self.provider.run_containers(), {"r1": cid})

    async def test_inventory_failure_cannot_bypass_capacity(self):
        with patch.object(self.client, "list_containers", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            await self.reserve("r1")
        self.assertFalse(self.engine.containers)

    async def test_simultaneous_first_creation_reserves_only_one_slot(self):
        create = self.client.create

        async def delayed_create(*args):
            await asyncio.sleep(0)
            return await create(*args)

        with patch.object(self.client, "create", side_effect=delayed_create):
            results = await asyncio.gather(self.reserve("r1"), self.reserve("r2"), return_exceptions=True)
        self.assertEqual(sum(isinstance(result, DockerCapacityError) for result in results), 1)
        self.assertEqual(len(self.engine.containers), 1)
        self.assertIn(next(iter(self.engine.containers)), results)
