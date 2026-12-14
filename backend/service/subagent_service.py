from datetime import datetime
from hashlib import sha256
from typing import TypedDict
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import AgentRun, AgentSession, Message
from backend.database.repositories import AgentRepository, AgentRunRepository, AgentSessionRepository
from backend.model import get_enabled_model
from backend.service.arq_queue_servcie import enqueue_agent_run
from backend.service.input_message_service import AgentInputMsg


class SubAgentMessageRecord(TypedDict):
    id: int
    agent_session_id: int
    agent_run_id: str
    role: str
    content: str
    status: str
    request_id: str | None


class SubAgentRunRecord(TypedDict):
    run_id: str
    thread_id: str
    agent_session_id: int
    parent_agent_session_id: int
    created_by_run_id: str
    trigger_message_id: int
    request_id: str
    agent_slug: str
    status: str
    stream_url: str
    message: SubAgentMessageRecord


class SubAgentRunStatus(TypedDict):
    run_id: str
    thread_id: str
    agent_session_id: int
    created_by_run_id: str
    agent_slug: str
    status: str
    terminal: bool
    error: str | None
    created_at: str | None
    started_at: str | None
    finished_at: str | None
    updated_at: str | None


SUBAGENT_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def _datetime_text(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _serialize_subagent_run_status(run: AgentRun) -> SubAgentRunStatus:
    status = str(run.agent_status)
    return {
        "run_id": str(run.id),
        "thread_id": str(run.thread_id),
        "agent_session_id": int(run.agent_session_id),
        "created_by_run_id": str(run.created_by_run_id),
        "agent_slug": str(run.agent_id),
        "status": status,
        "terminal": status in SUBAGENT_TERMINAL_STATUSES,
        "error": str(run.error) if run.error is not None else None,
        "created_at": _datetime_text(run.created_at),
        "started_at": _datetime_text(run.started_at),
        "finished_at": _datetime_text(run.finished_at),
        "updated_at": _datetime_text(run.updated_at),
    }


def _build_record(
    *,
    agent_session: AgentSession,
    parent_agent_session_id: int,
    message: Message,
    run: AgentRun,
) -> SubAgentRunRecord:
    return {
        "run_id": str(run.id),
        "thread_id": str(agent_session.thread_id),
        "agent_session_id": int(agent_session.id),
        "parent_agent_session_id": parent_agent_session_id,
        "created_by_run_id": str(run.created_by_run_id),
        "trigger_message_id": int(message.id),
        "request_id": str(run.request_id),
        "agent_slug": str(run.agent_id),
        "status": str(run.agent_status),
        "stream_url": (
            f"/api/agent/runs/{run.id}/events?thread_id={agent_session.thread_id}"
        ),
        "message": {
            "id": int(message.id),
            "agent_session_id": int(message.agent_session_id),
            "agent_run_id": str(message.agent_run_id),
            "role": str(message.role),
            "content": str(message.content),
            "status": str(message.status),
            "request_id": (str(message.request_id) if message.request_id is not None else None),
        },
    }


class SubAgentRunService:
    """创建子智能体会话和触发消息，持久化 Run 后统一入队。"""

    def __init__(self, db: AsyncSession) -> None:
        self.db: AsyncSession = db
        self.run_repository = AgentRunRepository(db)
        self.agent_session_repository = AgentSessionRepository(db)

    async def create_subagent_record(
        self,
        *,
        created_by_run_id: str,
        agent_slug: str,
        input_message: AgentInputMsg,
        uid: str,
        tool_call_id: str,
        request_id: str,
    ) -> SubAgentRunRecord:
        """落库并确认子会话、触发消息和运行记录，入队后立即返回。"""

        record = await self._persist_record(
            created_by_run_id=created_by_run_id,
            agent_slug=agent_slug,
            input_message=input_message,
            uid=uid,
            tool_call_id=tool_call_id,
            request_id=request_id,
        )
        await enqueue_agent_run(record["run_id"])
        return record

    async def get_parent_run(self, *, created_by_run_id: str) -> AgentRun:
        """按父 Agent context 中的 Run ID 查询父 Run。"""

        parent_run = await self.run_repository.get_run(created_by_run_id)

        if parent_run is None:
            raise ValueError(f"父 Agent Run 不存在：{created_by_run_id}")
        return parent_run

    async def get_child_run_status(
        self,
        *,
        created_by_run_id: str,
        run_id: str,
    ) -> SubAgentRunStatus:
        """校验父子 Run 归属并返回子 Agent Run 的数据库生命周期状态。"""

        run = await self.run_repository.get_subagent_run_for_parent(
            run_id=run_id,
            parent_run_id=created_by_run_id,
        )

        if run is None:
            raise ValueError(f"子智能体运行不存在或不属于当前父运行：{run_id}")
        return _serialize_subagent_run_status(run)

    async def _persist_record(
        self,
        *,
        created_by_run_id: str,
        agent_slug: str,
        input_message: AgentInputMsg,
        uid: str,
        tool_call_id: str,
        request_id: str,
    ) -> SubAgentRunRecord:
        # TODO 需要再完善一下，因为目前来说，子 agent 落库的流程还没有梳理清楚， 2026-07-20

        try:
            parent_run = await self.run_repository.get_run(created_by_run_id)
            if parent_run is None:
                raise ValueError(f"父运行不存在：{created_by_run_id}")

            parent_agent_session = (
                await self.agent_session_repository.get_agent_session_by_id(
                    int(parent_run.agent_session_id)  # ty:ignore[invalid-argument-type]
                )
            )
            if parent_agent_session is None:
                raise ValueError(f"父会话不存在：{parent_run.agent_session_id}")
            if str(parent_agent_session.uid) != str(parent_run.uid):
                raise ValueError("父运行与父会话的用户归属不一致")

            agent = await AgentRepository(self.db).get_by_slug_for_run_type(slug=agent_slug, run_type="subagent")
            if agent is None:
                raise ValueError("子智能体不存在或已停用")
            agent_model = (agent.agent_config or {}).get("model_spec")
            selected_model = (
                agent_model
                if (isinstance(agent_model, str) and agent_model)
                else (parent_run.run_metadata or {}).get("model_spec")
            )
            resolved_model = await get_enabled_model(self.db, selected_model, category="chat")
            model = resolved_model.model_ref

            child_thread_id = str(uuid4())

            child_agent_session = await self.agent_session_repository.create_agent_session(
                uid=uid,
                thread_id=child_thread_id,
                agent_slug=agent_slug,
                agent_session_metadata={"model_spec": model},
            )
            trigger_message = (
                await self.agent_session_repository.create_agent_input_message(
                    agent_session_id=int(child_agent_session.id),
                    content=input_message.content,
                    image_content=input_message.image_content,
                    message_type=input_message.msg_type,
                )
            )
            child_request_id = sha256(
                f"{uid}:{tool_call_id}:{request_id}".encode()
            ).hexdigest()
            trigger_message.request_id = child_request_id
            child_run = await self.run_repository.create_run(
                run_id=str(uuid4()),
                thread_id=child_thread_id,
                agent_session_id=int(child_agent_session.id),
                uid=uid,
                agent_slug=agent_slug,
                request_id=child_request_id,
                trigger_message_id=int(trigger_message.id),
                run_type="subagent",
                created_by_run_id=created_by_run_id,
                run_metadata={"tool_call_id": tool_call_id, "model_spec": model},
            )
            await self.agent_session_repository.create_subagent_relation(
                uid=uid,
                parent_agent_session=parent_agent_session,
                child_agent_session=child_agent_session,
                created_by_run_id=created_by_run_id,
            )
            trigger_message.agent_run_id = child_run.id
            await self.db.flush()
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

        return _build_record(
            agent_session=child_agent_session,
            parent_agent_session_id=int(parent_agent_session.id),
            message=trigger_message,
            run=child_run,
        )
