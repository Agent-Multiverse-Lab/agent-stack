"""在执行归属内投递消息与观察成员，消息本身不创建输入。"""

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentSession, CooperationEvent
from backend.infrastructure.database.session import session_context
from backend.services.agent_service.collaboration.sessions import identity
from backend.services.agent_service.repositories.agent_run_request_repository import AgentRunRequestRepository
from backend.services.agent_service.repositories.cooperation_events import CooperationEventRepository
from backend.services.agent_service.repositories.cooperation_runtime import occupied_slots
from backend.services.agent_service.repositories.cooperation_settings import get_cooperation_limits


def _update(event: CooperationEvent) -> dict:
    return {
        "event_id": event.id,
        "sender_thread_id": event.sender_thread_id,
        "kind": event.kind,
        "turn_id": event.turn_id,
        "run_id": event.run_id,
        **({"content": event.content} if event.kind == "message" else {"status": event.status}),
    }


class CooperationEvents(ABC):
    __slots__ = ()

    @abstractmethod
    async def _caller(self, db: AsyncSession) -> AgentRun:
        """由协作服务锁定并验证当前用户、会话、轮次和执行租约。"""

    @abstractmethod
    async def _lock_pair(self, db: AsyncSession, target: str) -> tuple[AgentRun, AgentSession]:
        """顺序锁定双方会话，复核来源与目标。"""

    async def send_message(self, *, target: str, content: str, tool_call_id: str) -> dict:
        if not tool_call_id or not content.strip() or len(content) > 100_000:
            raise ValueError("请提供有效的工具调用标识和 1 到 100000 个字符的消息")
        async with session_context() as db:
            run, recipient = await self._lock_pair(db, target)
            event = await CooperationEventRepository(db).append(
                run, target=recipient, content=content, tool_call_id=tool_call_id,
            )
            return {"status": "received", "message_id": event.id, "thread_id": recipient.thread_id}

    async def _caller_session(self, db: AsyncSession) -> tuple[AgentRun, AgentSession]:
        run = await self._caller(db)
        member = await db.get(AgentSession, run.agent_session_id)
        if member is None or member.deleted_at is not None or member.uid != run.uid:
            raise ValueError("当前协作会话不可用")
        return run, member

    async def cooperation_inbox(self, after: int) -> tuple[dict, list[dict]]:
        async with session_context() as db:
            run, member = await self._caller_session(db)
            limits = await get_cooperation_limits(db)
            occupied = await occupied_slots(db, member)
            current = identity(member)
            current.update(
                role="根会话" if member.thread_id == current["root_thread_id"] else "子会话",
                depth=current["path"].count("/") - 1,
                run_id=run.id,
                turn_id=run.turn_id,
                input_ids=await AgentRunRequestRepository(db).dispatched_input_ids(
                    uid=str(run.uid), thread_id=str(run.thread_id), run_id=str(run.id),
                ),
                max_cooperation_depth=limits.max_cooperation_depth,
                tree_execution_slots=limits.max_cooperation_concurrency,
                tree_occupied_slots=occupied,
                tree_available_slots=max(0, limits.max_cooperation_concurrency - occupied),
            )
            events = await CooperationEventRepository(db).read(member, after=after)
            return current, [_update(item) for item in events]

    async def wait_sessions(
        self, targets: list[str], *, after_cursor: int = 0, timeout_seconds: int = 300,
    ) -> dict:
        """只在创建等待点时按路径解析，恢复时按稳定 ID 校验权限。"""
        from backend.services.agent_service.collaboration.sessions import resolve_target

        if not 1 <= len(targets) <= 100 or not 0 <= after_cursor < 2**63 or not 1 <= timeout_seconds <= 1800:
            raise ValueError("请选择 1 到 100 个会话、有效游标和 1 到 1800 秒的等待时间")
        async with session_context() as db:
            _, member = await self._caller_session(db)
            ids = [str((await resolve_target(db, member, target)).thread_id) for target in dict.fromkeys(targets)]
            ids = list(dict.fromkeys(ids))
            events = await CooperationEventRepository(db).read(member, targets=ids, after=after_cursor)
            if events:
                return {"updates": [_update(e) for e in events], "cursor": events[-1].id, "wait_timed_out": False}
            return {
                "name": "wait_sessions", "mode": "any", "thread_ids": ids, "after_cursor": after_cursor,
                "deadline": (datetime.now(UTC) + timedelta(seconds=timeout_seconds)).isoformat(),
            }
