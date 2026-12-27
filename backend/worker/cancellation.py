"""一个 Worker 事件循环共享取消订阅。数据库裁决取消，Redis 只负责及时通知。"""

import asyncio

from backend.infrastructure.database import postgres_manager
from backend.infrastructure.observability import logger
from backend.infrastructure.queue.agent_runs import AGENT_RUN_CANCEL_CHANNEL, subscribe_redis_channel
from backend.services.agent_service.repositories import AgentRunRepository


class RunCancellationListener:
    def __init__(self) -> None:
        self._waiters: dict[str, set[asyncio.Event]] = {}
        self._reader: asyncio.Task[None] | None = None

    async def wait(self, run_id: str) -> bool:
        # 单独的 Event 标识本次执行，旧执行退出时不能注销同一 Run 的新执行。
        event = asyncio.Event()
        listeners = self._waiters.setdefault(run_id, set())
        listeners.add(event)
        if self._reader is None:
            self._reader = asyncio.create_task(self._listen())
        try:
            await self._check([run_id])
            await event.wait()
            return True
        finally:
            listeners.discard(event)
            if not listeners:
                del self._waiters[run_id]
            if not self._waiters:
                task, self._reader = self._reader, None
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _check(self, run_ids: list[str]) -> None:
        if not run_ids:
            return
        try:
            async with postgres_manager.get_async_session_context() as db:
                requested = await AgentRunRepository(db).cancel_requested_ids(run_ids)
        except Exception:
            logger.exception("取消状态查询失败，稍后重查")
            return
        for run_id in requested:
            for event in self._waiters.get(run_id, ()):
                event.set()

    async def _listen(self) -> None:
        loop = asyncio.get_running_loop()
        while self._waiters:
            try:
                async with subscribe_redis_channel(AGENT_RUN_CANCEL_CHANNEL) as channel:
                    deadline = loop.time() + 2
                    while self._waiters:
                        message = await channel.get_message(timeout=max(0.0, deadline - loop.time()))
                        # 订阅确认覆盖首次连接及重连。定期批量复查补偿发布丢失。
                        if loop.time() >= deadline or (message and message["type"] == "subscribe"):
                            await self._check(list(self._waiters))
                            deadline = loop.time() + 2
                        elif message and message["type"] == "message":
                            data = message["data"]
                            run_id = data.decode() if isinstance(data, bytes) else data
                            if run_id in self._waiters:
                                await self._check([run_id])
            except Exception:
                logger.exception("取消订阅中断，将重新订阅")
                await asyncio.sleep(1)
                await self._check(list(self._waiters))


_listener = RunCancellationListener()


async def wait_agent_run_cancel_signal(run_id: str) -> bool:
    return await _listener.wait(run_id)
