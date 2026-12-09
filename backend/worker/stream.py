import asyncio
import json
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from backend.service.arq_queue_servcie import (
    RUN_REDIS_TTL_SECONDS,
    write_agent_run_stream_event,
)
from backend.utils import logger
from backend.worker.lease import AgentRunController


@dataclass
class StreamEventBucket:
    char_counts: int = 0
    chunks: list[dict[str, Any]] = field(default_factory=list)
    last_release: float = field(default_factory=time.monotonic)


_ALL_STREAM_THREADS = object()


def resolve_thread_id(
    stream_agent_chunk: object,
    thread_id: str | None = None,
) -> str | None:
    """从流事件中提取有效的 thread_id，缺失时回退到默认值。"""
    if not isinstance(stream_agent_chunk, Mapping):
        return thread_id

    default_thread_id = thread_id
    for source in (
        stream_agent_chunk,
        stream_agent_chunk.get("configurable"),
        stream_agent_chunk.get("metadata"),
        stream_agent_chunk.get("agent_execute_state"),
        stream_agent_chunk.get("meta"),
    ):
        if not isinstance(source, Mapping):
            continue
        thread_id = source.get("thread_id")
        if isinstance(thread_id, str) and thread_id.strip():
            return thread_id.strip()

    return default_thread_id


async def cancellable_stream(
    stream: AsyncIterator[tuple[str, Any]],
    *,
    run_controller: AgentRunController,
) -> AsyncIterator[tuple[str, Any]]:
    """逐条消费 Agent 流，并等待 Run Context 的取消信号。"""
    while True:
        cancel_task = asyncio.create_task(run_controller.wait_cancel_signal())
        stream_task = asyncio.create_task(anext(stream))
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

    return await write_stream_event(run_id, "end", payload, thread_id)


def map_stream_event(chunk: dict[str, Any]) -> tuple[str, Any]:
    # 映射具体的类型
    status = chunk.get("status") or "some_event"
    if status == "loading":
        return "messages", chunk
    if status == "agent_state":
        return "custom", {
            "name": "agent_state",
            "chunk": chunk,
            "agent_state": chunk.get("response"),
        }
    if status == "agent_execute_event":
        return "custom", {
            "name": "agent_execute_event",
            "chunk": chunk,
            "event": chunk.get("event"),
        }
    if status == "ask_human":
        pending_interrupt = chunk["pending_interrupt"]
        return "interrupt", {
            **pending_interrupt,
            "created_by_run_id": chunk.get("run_id") or pending_interrupt["run_id"],
        }
    if status == "finished":
        return "end", {"status": "completed", "chunk": chunk}

    raise ValueError(f"不支持的流事件状态：{status}")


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

    def calculate_character_count(self, chunk: dict[str, Any]) -> int:
        response = chunk.get("response")
        chunk_size = len(response) if isinstance(response, str) else 0
        stream_event = chunk.get("stream_event")
        events = (
            [stream_event]
            if isinstance(stream_event, dict)
            else stream_event
            if isinstance(stream_event, list)
            else []
        )
        for event in events:
            if not isinstance(event, dict):
                continue
            for key in (
                "content",
                "content_delta",
                "reasoning_content",
                "additional_reasoning_content",
                "args_delta",
            ):
                value = event.get(key)
                if isinstance(value, str):
                    chunk_size += len(value)
        return chunk_size

    @staticmethod
    def should_release_immediately(chunk: dict[str, Any]) -> bool:
        stream_event = chunk.get("stream_event")
        events = (
            [stream_event]
            if isinstance(stream_event, dict)
            else stream_event
            if isinstance(stream_event, list)
            else []
        )
        return any(
            isinstance(event, dict) and event.get("type") == "tool_call"
            for event in events
        )

    async def append(
        self,
        chunk: dict[str, Any],
        thread_id: str | None = None,
    ) -> None:
        """把原始 chunk 保存到 thread_id 对应的 Bucket。"""

        bucket = self.chunk_buckets.setdefault(thread_id, StreamEventBucket())
        bucket.chunks.append(chunk)
        bucket.char_counts += self.calculate_character_count(chunk)

        if (
            self.should_release_immediately(chunk)
            or bucket.char_counts >= self.character_limit
            or time.monotonic() - bucket.last_release >= self.interval_seconds
        ):
            await self.release(thread_id)

    async def release(
        self,
        thread_id: str | None | object = _ALL_STREAM_THREADS,
    ) -> None:
        """写入并清空指定 thread，未指定时释放当前 Run 的全部 Bucket。"""

        thread_ids = (
            tuple(self.chunk_buckets)
            if thread_id is _ALL_STREAM_THREADS
            else (thread_id,)
        )
        for bucket_thread_id in thread_ids:
            bucket = self.chunk_buckets.get(bucket_thread_id)
            if bucket is None or not bucket.chunks:
                continue

            await write_stream_event(
                self.run_id,
                "messages",
                {"items": list(bucket.chunks)},
                bucket_thread_id,
            )
            bucket.chunks.clear()
            bucket.char_counts = 0
            bucket.last_release = time.monotonic()


def normalize_stream_agent_chunk(stream_agent_chunk_bytes: bytes) -> list[dict]:
    stream_agent_chunk_text = stream_agent_chunk_bytes.decode("utf-8")
    stream_agent_chunks: list[dict] = []
    for line in stream_agent_chunk_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            stream_agent_chunks.append(json.loads(line))
        except Exception:
            logger.warning(f"解析输出流失败{line}")
    return stream_agent_chunks
