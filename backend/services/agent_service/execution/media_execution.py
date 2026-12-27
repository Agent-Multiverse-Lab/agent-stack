"""图片和 OCR 的短事务执行校验。文件和网络操作都在事务之外进行。"""

from datetime import UTC, datetime

from sqlalchemy import select

from backend.infrastructure.database import session_context
from backend.infrastructure.database.models import Agent, AgentRun, AgentRunExecution, AgentSession, User
from backend.services.agent_service.repositories import AgentSessionRepository


class MediaExecutionExpired(Exception):
    """缺少受信执行身份、执行已被收回或工作区绑定已改变。"""


async def require_media_execution(context, previous: str | None = None) -> str:
    if not all(getattr(context, key, None) for key in ("uid", "thread_id", "request_id", "run_id", "worker_id")):
        raise MediaExecutionExpired
    visible = AgentSessionRepository.accessible_sessions(context.uid).with_only_columns(AgentSession.id)
    async with session_context() as db:
        execution_id = await db.scalar(
            select(AgentRunExecution.id)
            .select_from(AgentRun)
            .join(AgentRunExecution, AgentRunExecution.run_id == AgentRun.id)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .join(Agent, Agent.slug == AgentRun.agent_id)
            .join(User, User.uid == AgentRun.uid)
            .where(
                AgentRun.id == context.run_id, AgentRun.request_id == context.request_id,
                AgentRun.uid == context.uid, AgentRun.thread_id == context.thread_id,
                AgentRun.worker_id == context.worker_id, AgentRun.agent_status == "running",
                AgentRunExecution.worker_id == context.worker_id, AgentRunExecution.finished_at.is_(None),
                AgentRunExecution.status == "running", AgentRunExecution.lease_expires_at > datetime.now(UTC),
                AgentSession.id.in_(visible), AgentSession.thread_id == context.thread_id,
                AgentSession.agent_id == AgentRun.agent_id, AgentSession.cooperation_stopped.is_(False),
                AgentSession.workdir_path == context.workdir_path, User.is_active.is_(True), Agent.enabled.is_(True),
            )
        )
    if not execution_id or (previous is not None and execution_id != previous):
        raise MediaExecutionExpired
    return execution_id
