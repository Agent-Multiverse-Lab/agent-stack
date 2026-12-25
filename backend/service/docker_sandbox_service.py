"""只通过数据库投递空闲实例回收请求，不向 API 进程授予 Docker 权限。"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.models.docker_sandbox import DockerSandbox
from backend.agents.repositories import AgentRunRepository, AgentSessionRepository
from backend.database.models import AgentRun, AgentSession


def _visible(uid: str):
    accessible = AgentSessionRepository.accessible_sessions(uid).with_only_columns(AgentSession.id)
    return (
        select(DockerSandbox, AgentRun)
        .join(AgentRun, AgentRun.id == DockerSandbox.run_id)
        .where(AgentRun.uid == uid, AgentRun.agent_session_id.in_(accessible))
    )


async def list_instances(db: AsyncSession, uid: str) -> list[dict]:
    rows = await db.execute(_visible(uid).order_by(AgentRun.created_at.desc(), AgentRun.id))
    now = datetime.now(UTC)
    items = []
    for record, run in rows:
        releasing = (
            record.cleanup_requested or run.runtime_cleanup_pending or run.agent_status != "running"
            or record.owner != run.worker_id or not run.lease_expires_at
            or run.lease_expires_at.replace(tzinfo=UTC) <= now
            or (record.deadline and record.deadline.replace(tzinfo=UTC) <= now)
        )
        items.append({
            "generation": record.generation,
            "run_id": record.run_id,
            "thread_id": run.thread_id,
            "command_id": record.command_id,
            "deadline": record.deadline,
            "status": "releasing" if releasing else "running" if record.command_id else "idle",
        })
    return items


async def request_rebuild(db: AsyncSession, uid: str, generation: str) -> None:
    # 与启动和回收保持相同的加锁顺序。锁内复查代次，避免旧页面回收新实例。
    repo = AgentRunRepository(db)
    query = _visible(uid).where(DockerSandbox.generation == generation)
    run_id = await db.scalar(query.with_only_columns(DockerSandbox.run_id))
    if not run_id or await repo.get_run(run_id, for_update=True) is None:
        raise LookupError("沙箱实例不存在或已更换")
    record = await db.scalar(query.with_for_update(of=DockerSandbox).execution_options(populate_existing=True))
    if record is None:
        raise LookupError("沙箱实例不存在或已更换")
    if record.cleanup_requested:
        return
    if record.command_id or (await repo.check_run_stopped(run_id, worker_id=record.owner)).stopped:
        raise ValueError("仅可重建空闲且仍属于当前执行的实例")
    record.cleanup_requested = True
    await db.flush()
