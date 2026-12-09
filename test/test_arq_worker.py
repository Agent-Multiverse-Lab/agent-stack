"""使用真实 ARQ 调度逻辑和模拟 Redis，验证本地活跃任务过滤。"""

import asyncio
import runpy
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

from arq.constants import in_progress_key_prefix
from redis.exceptions import WatchError

from backend.worker.app import ArqWorker


async def sample_job(ctx):
    pass


class ArqWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pipe = MagicMock()
        self.pipe.__aenter__.return_value = self.pipe
        self.pipe.watch = AsyncMock()
        self.pipe.exists = AsyncMock(return_value=False)
        self.pipe.zscore = AsyncMock(return_value=1)
        self.pipe.execute = AsyncMock(return_value=[True])
        self.pool = MagicMock()
        self.pool.pipeline.return_value = self.pipe
        self.release = asyncio.Event()
        self.worker = ArqWorker(
            functions=[sample_job],
            redis_pool=self.pool,
            queue_name="test-runs",
            max_jobs=2,
            handle_signals=False,
        )

        async def run_job(job_id, score):
            await self.release.wait()

        self.worker.run_job = AsyncMock(side_effect=run_job)
        self.worker.heart_beat = AsyncMock()

    async def asyncTearDown(self):
        self.release.set()
        await asyncio.gather(*self.worker.tasks.values(), return_exceptions=True)

    async def test_poll_skips_local_active_job_and_starts_new_job(self):
        await self.worker.start_jobs([b"a"])
        original = self.worker.tasks["a"]
        self.pipe.reset_mock()
        self.pool.zrangebyscore = AsyncMock(return_value=[b"a", b"b"])

        await self.worker._poll_iteration()
        await asyncio.sleep(0)

        self.pool.zrangebyscore.assert_awaited_once()
        self.pipe.watch.assert_awaited_once_with(in_progress_key_prefix + "b")
        self.pipe.exists.assert_awaited_once_with(in_progress_key_prefix + "b")
        self.pipe.zscore.assert_awaited_once_with("test-runs", "b")
        self.pipe.execute.assert_awaited_once()
        self.assertIs(self.worker.tasks["a"], original)
        self.assertEqual(self.worker.job_counter, 2)
        self.assertEqual(self.worker.run_job.await_args_list, [call("a", 1), call("b", 1)])

    async def test_only_active_jobs_do_not_access_redis(self):
        await self.worker.start_jobs([b"a"])
        self.pool.reset_mock()

        await self.worker.start_jobs([b"a"])

        self.pool.pipeline.assert_not_called()
        self.assertEqual(self.worker.job_counter, 1)

    async def test_finished_job_can_be_claimed_again_for_retry(self):
        await self.worker.start_jobs([b"a"])
        previous = self.worker.tasks["a"]
        self.release.set()
        await previous
        self.release.clear()
        self.assertEqual(self.worker.job_counter, 0)
        self.pipe.reset_mock()

        await self.worker.start_jobs([b"a"])

        self.pipe.watch.assert_awaited_once_with(in_progress_key_prefix + "a")
        self.pipe.execute.assert_awaited_once()
        self.assertIsNot(self.worker.tasks["a"], previous)
        self.assertEqual(self.worker.job_counter, 1)

    async def test_other_worker_claim_is_checked_and_next_job_uses_free_slot(self):
        await self.worker.start_jobs([b"a"])
        self.pipe.reset_mock()
        self.pipe.exists.side_effect = lambda key: key == in_progress_key_prefix + "b"

        await self.worker.start_jobs([b"a", b"b", b"c", b"d"])

        self.assertEqual(
            self.pipe.watch.await_args_list,
            [call(in_progress_key_prefix + "b"), call(in_progress_key_prefix + "c")],
        )
        self.pipe.execute.assert_awaited_once()
        self.assertEqual(set(self.worker.tasks), {"a", "c"})
        self.assertEqual(self.worker.job_counter, 2)

    async def test_redis_claim_race_releases_slot_for_next_job(self):
        self.pipe.execute.side_effect = [WatchError(), [True], [True]]

        await self.worker.start_jobs([b"a", b"b", b"c"])

        self.assertEqual(set(self.worker.tasks), {"b", "c"})
        self.assertEqual(self.worker.job_counter, 2)

    async def test_deferred_or_removed_job_is_not_started(self):
        self.pipe.zscore.side_effect = [float("inf"), None, 1]

        await self.worker.start_jobs([b"a", b"b", b"c"])

        self.pipe.execute.assert_awaited_once()
        self.assertEqual(set(self.worker.tasks), {"c"})
        self.assertEqual(self.worker.job_counter, 1)


class WorkerMainTest(unittest.TestCase):
    def test_module_entry_starts_custom_worker_with_settings(self):
        settings = SimpleNamespace(
            functions=[sample_job],
            queue_name="test-runs",
            max_jobs=2,
            on_startup=AsyncMock(),
            on_shutdown=AsyncMock(),
        )
        app_module = ModuleType("backend.worker.app")
        app_module.WorkerSettings = settings
        worker_class = MagicMock()
        app_module.ArqWorker = worker_class

        with (
            patch.dict(sys.modules, {"backend.worker.app": app_module}),
            patch("logging.config.dictConfig") as configure_logging,
        ):
            runpy.run_module("backend.worker.worker_main", run_name="__main__")

        configure_logging.assert_called_once()
        worker_class.assert_called_once_with(**vars(settings))
        worker_class.return_value.run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
