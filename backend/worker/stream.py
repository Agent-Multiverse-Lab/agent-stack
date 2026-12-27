import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from backend.infrastructure.queue.agent_runs import (
    RUN_REDIS_TTL_SECONDS,
    write_agent_run_stream_event,
)
from backend.services.agent_service.event_types import DELTA_EVENTS, STREAM_UPDATES, TERMINAL_EVENTS
from backend.services.agent_service.event_types import AgentSessionEventType as EventType
from backend.worker.lease import AgentRunController


@dataclass
class StreamEventBucket:
    char_counts: int = 0
    chunks: list[dict[str, Any]] = field(default_factory=list)
    last_release: float = field(default_factory=time.monotonic)


_ALL_STREAM_THREADS = object()


async def cancellable_stream[T](
    stream: AsyncIterator[T],
    *,
    run_controller: AgentRunController,
) -> AsyncIterator[T]:
    """逐条消费 Agent 流，并等待 Run Context 的取消信号。"""
    while True:
        cancel_task = asyncio.create_task(run_controller.wait_cancel_signal())
        stream_task = asyncio.ensure_future(anext(stream))
        try:
            done, _ = await asyncio.wait(
                {stream_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done:
                await cancel_task
                raise asyncio.CancelledError()
            try:
                chunk = stream_task.result()
            except StopAsyncIteration:
                return
        finally:
            # asyncio.wait 不会随外层取消自动取消它等待的独立任务。
            # 先回收两个子任务，再传播原始异常或向调用方交付 chunk。
            for task in (stream_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(stream_task, cancel_task, return_exceptions=True)

        yield chunk


async def write_stream_event(
    run_id: str,
    event_type: str,
    payload: dict[str, Any],
    thread_id: str | None = None,
) -> str:
    """写入普通 Agent Run Stream 事件。"""

    return await write_agent_run_stream_event(
        run_id,
        event_type,
        payload,
        thread_id,
        ttl_seconds=RUN_REDIS_TTL_SECONDS,
    )


async def write_end_stream_event(
    run_id: str,
    payload: dict[str, Any],
    thread_id: str | None = None,
) -> str:
    """写入 Agent Run Stream 终态事件。"""

    return await write_stream_event(run_id, TERMINAL_EVENTS[payload["status"]], payload, thread_id)


def map_stream_event(chunk: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """将已提交的交互请求或公开的会话事件写入 Redis。"""
    if chunk.get("status") == "ask_human":
        pending = chunk["pending_interrupt"]
        return EventType.INTERACTION_REQUIRED, {
            **pending,
            "created_by_run_id": chunk.get("run_id") or pending["run_id"],
        }

    event_type = chunk.get("type")
    if event_type not in STREAM_UPDATES:
        raise ValueError(f"不支持的会话事件类型：{event_type}")
    return event_type, {key: value for key, value in chunk.items() if key not in {"type", "thread_id"}}


class StreamEventSmoother:
    """按 thread_id 分桶保存连续的消息流事件。"""

    def __init__(
        self,
        *,
        run_id: str,
        character_limit: int,
        interval_ms: int = 100,
    ) -> None:
        """初始化单个 Agent Run 的消息缓冲。"""

        if character_limit < 1:
            raise ValueError("character_limit 必须大于 0")
        if interval_ms < 1:
            raise ValueError("interval_ms 必须大于 0")

        self.run_id = run_id
        self.character_limit = character_limit
        self.interval_seconds = interval_ms / 1000
        self.chunk_buckets: dict[str | None, StreamEventBucket] = {}

    @staticmethod
    def _identity(chunk: dict[str, Any]) -> tuple:
        return chunk["type"], chunk["message_id"], chunk.get("index"), chunk.get("namespace")

    async def append(self, chunk: dict[str, Any], thread_id: str | None = None) -> None:
        """合并同一内容块的相邻增量，切换类型或来源前先发送上一段。"""
        if chunk["type"] not in DELTA_EVENTS:
            raise ValueError("只有正文和推理增量可进入缓冲区")
        bucket = self.chunk_buckets.setdefault(thread_id, StreamEventBucket())
        if bucket.chunks and self._identity(bucket.chunks[0]) != self._identity(chunk):
            await self.release(thread_id)
        bucket.chunks.append(chunk)
        bucket.char_counts += len(chunk["delta"])
        if bucket.char_counts >= self.character_limit or time.monotonic() - bucket.last_release >= self.interval_seconds:
            await self.release(thread_id)

    async def release(self, thread_id: str | None | object = _ALL_STREAM_THREADS) -> None:
        for target, bucket in self.chunk_buckets.items():
            if thread_id is not _ALL_STREAM_THREADS and target != thread_id:
                continue
            if not bucket.chunks:
                continue
            event_type, payload = map_stream_event(bucket.chunks[0])
            payload["delta"] = "".join(chunk["delta"] for chunk in bucket.chunks)
            if len(bucket.chunks) > 1 and "seq" in bucket.chunks[-1]:
                payload["last_seq"] = bucket.chunks[-1]["seq"]
            await write_stream_event(self.run_id, event_type, payload, target)
            bucket.chunks.clear()
            bucket.char_counts = 0
            bucket.last_release = time.monotonic()
