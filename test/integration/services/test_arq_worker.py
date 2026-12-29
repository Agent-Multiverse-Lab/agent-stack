"""真实 Redis 上的 ARQ 任务认领和 Worker 流事件。"""

import asyncio
import json
from uuid import uuid4

from arq.constants import in_progress_key_prefix, job_key_prefix
from arq.worker import Retry, func, get_kwargs

from backend.infrastructure.queue.agent_runs import RUN_REDIS_TTL_SECONDS, queue_event_stream_key
from backend.services.agent_service.event_types import AgentSessionEventType as Event
from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.worker.app import ArqWorker, WorkerSettings
from backend.worker.stream import StreamEventSmoother, write_end_stream_event
from test.support.redis_queue import RedisQueueTestCase


class ArqWorkerTest(RedisQueueTestCase):
    def worker(self, job):
        settings = get_kwargs(WorkerSettings)
        settings.update(functions=[func(job, name=job.__name__)], redis_pool=self.pool, queue_name=self.queue, max_jobs=2,
                        handle_signals=False, keep_result=0, on_startup=None, on_shutdown=None)
        worker = ArqWorker(**settings)
        self.addAsyncCleanup(worker.close)
        return worker

    async def test_active_foreign_deferred_and_removed_jobs_leave_slots_for_ready_jobs(self):
        started = asyncio.Queue()
        release = asyncio.Event()

        async def hold(ctx):
            await started.put(ctx["job_id"])
            await release.wait()

        local, other = self.worker(hold), self.worker(hold)

        async def submit(**options):
            job = await self.pool.enqueue_job("hold", _queue_name=self.queue, **options)
            return job.job_id.encode()

        first = await submit()
        second = await submit()
        deferred = await submit(_defer_by=300)
        removed = await submit()
        await self.pool.zrem(self.queue, removed)
        await self.pool.delete(job_key_prefix + removed.decode())
        try:
            async with asyncio.timeout(5):
                await local.start_jobs([first])
                self.assertEqual(await started.get(), first.decode())
                # Redis 锁提前过期，本进程仍不得第二次启动活跃任务。
                lock = in_progress_key_prefix + first.decode()
                await self.pool.delete(lock)
                await local.start_jobs([first])
                self.assertEqual(local.job_counter, 1)
                await self.pool.set(lock, b"1", ex=30)
                # 两个 Worker 同时抢同一个任务，只有一个能执行。
                await asyncio.gather(local.start_jobs([second]), other.start_jobs([second]))
                self.assertEqual(await started.get(), second.decode())
                self.assertEqual(local.job_counter + other.job_counter, 2)
                available = local if local.job_counter == 1 else other
                third = await submit()
                await available.start_jobs([first, second, deferred, removed, third])
                self.assertEqual(await started.get(), third.decode())
                self.assertEqual(local.job_counter + other.job_counter, 3)
                self.assertTrue(started.empty())
        finally:
            release.set()
            await asyncio.gather(*local.tasks.values(), *other.tasks.values())
        self.assertEqual(local.jobs_complete + other.jobs_complete, 3)
        self.assertEqual(await self.pool.zrange(self.queue, 0, -1), [deferred])

    async def test_poll_reclaims_a_finished_retry_under_the_same_job_id(self):
        attempts = []

        async def retry_once(ctx):
            attempts.append((ctx["job_id"], ctx["job_try"]))
            if ctx["job_try"] == 1:
                raise Retry()

        worker = self.worker(retry_once)
        job = await self.pool.enqueue_job("retry_once", _queue_name=self.queue)
        async with asyncio.timeout(5):
            for _ in range(2):
                await worker._poll_iteration()
                await worker.tasks[job.job_id]
        self.assertEqual(attempts, [(job.job_id, 1), (job.job_id, 2)])
        self.assertEqual((worker.jobs_retried, worker.jobs_complete, worker.job_counter), (1, 1, 0))
        await self.assert_jobs()

    async def test_delta_limit_and_elapsed_interval_flush_only_their_thread(self):
        run_id = self.track_stream(str(uuid4()))
        smoother = StreamEventSmoother(run_id=run_id, character_limit=4, interval_ms=60_000)
        base = {"type": Event.OUTPUT_TEXT_DELTA, "message_id": "m"}
        for seq, (thread, delta) in enumerate([("t1", "ab"), ("t2", "x"), ("t1", "c")], 1):
            await smoother.append({**base, "delta": delta, "seq": seq}, thread)
        stream = queue_event_stream_key(run_id)
        self.assertEqual(await self.pool.xlen(stream), 0)
        await smoother.append({**base, "delta": "d", "seq": 4}, "t1")
        self.assertEqual(await self.pool.xlen(stream), 1)
        smoother.chunk_buckets["t2"].last_release -= 61
        await smoother.append({**base, "delta": "y", "seq": 5}, "t2")
        self.assertEqual(await self.pool.xlen(stream), 2)
        await write_end_stream_event(run_id, {"status": "completed", "result": "done"}, "t1")
        first, second, end = await self.events(run_id)
        self.assertEqual([row["thread_id"] for row in (first, second, end)], ["t1", "t2", "t1"])
        self.assertEqual(first["payload"], {"message_id": "m", "delta": "abcd", "seq": 1, "last_seq": 4})
        frame = format_agent_run_sse("1-0", first)
        self.assertIn("event: agent.session.turn.output_text.delta\n", frame)
        data = json.loads(frame.split("data: ", 1)[1])
        self.assertEqual((data["run_id"], data["thread_id"], data["message_id"], data["delta"]), (run_id, "t1", "m", "abcd"))
        self.assertNotIn("checkpoint", frame)
        self.assertEqual(second["payload"], {"message_id": "m", "delta": "xy", "seq": 2, "last_seq": 5})
        self.assertEqual(end["event_type"], Event.COMPLETED)
        self.assertEqual(end["payload"], {"status": "completed", "result": "done"})
        self.assertAlmostEqual(await self.pool.ttl(stream), RUN_REDIS_TTL_SECONDS, delta=5)

    async def test_deltas_are_separated_by_type_message_block_and_namespace(self):
        run_id = self.track_stream(str(uuid4()))
        smoother = StreamEventSmoother(run_id=run_id, character_limit=512)
        text = Event.OUTPUT_TEXT_DELTA
        chunks = [
            (Event.REASONING_DELTA, "a", 0, [], "check"),
            (text, "a", 0, [], "hello"),
            (text, "b", 0, [], "other"),
            (text, "b", 1, [], "next"),
            (text, "b", 1, ["child"], "child"),
        ]
        for kind, message_id, index, namespace, delta in chunks:
            await smoother.append({
                "type": kind, "message_id": message_id, "index": index, "namespace": namespace, "delta": delta,
            }, "t")
        await smoother.release()
        actual = []
        for event in await self.events(run_id):
            payload = event["payload"]
            actual.append((event["event_type"], payload["message_id"], payload["index"], payload["namespace"], payload["delta"]))
        self.assertEqual(actual, chunks)
