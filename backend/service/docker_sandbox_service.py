"""通过数据库投递单条命令取消和空闲实例回收请求，不向 API 进程授予 Docker 权限。"""

from datetime import UTC, datetime
from itertools import groupby
from operator import itemgetter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.models.docker_sandbox import DockerCommand, DockerSandbox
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
    # 一次查询取得容器与命令的同一份快照。命令超时仅涉及该命令，不意味着整个容器在回收。
    rows = await db.execute(
        _visible(uid)
        .add_columns(DockerCommand)
        .outerjoin_from(DockerSandbox, DockerCommand, DockerCommand.run_id == DockerSandbox.run_id)
        .order_by(AgentRun.created_at.desc(), AgentRun.id, DockerCommand.deadline, DockerCommand.command_id)
    )
    now = datetime.now(UTC)
    items = []
    for (record, run), group in groupby(rows, key=itemgetter(0, 1)):
        releasing = (
            record.cleanup_requested or run.runtime_cleanup_pending or run.agent_status != "running"
            or record.owner != run.worker_id or not run.lease_expires_at
            or run.lease_expires_at.replace(tzinfo=UTC) <= now
        )
        commands = [
            {
                "command_id": command.command_id,
                "deadline": command.deadline,
                "cancel_requested": command.cancel_requested,
            }
            for _, _, command in group if command is not None
        ]
        items.append({
            "generation": record.generation,
            "run_id": record.run_id,
            "thread_id": run.thread_id,
            "commands": commands,
            # 兼容旧客户端的单命令视图。
            "command_id": commands[0]["command_id"] if commands else None,
            "deadline": commands[0]["deadline"] if commands else None,
            "status": "releasing" if releasing else "running" if commands else "idle",
        })
    return items


async def _lock_instance(db: AsyncSession, uid: str, generation: str) -> DockerSandbox:
    # 与启动和回收保持相同的加锁顺序。锁内复查代次，避免旧页面回收新实例。
    repo = AgentRunRepository(db)
    query = _visible(uid).where(DockerSandbox.generation == generation)
    run_id = await db.scalar(query.with_only_columns(DockerSandbox.run_id))
    if not run_id or await repo.get_run(run_id, for_update=True) is None:
        raise LookupError("沙箱实例不存在或已更换")
    record = await db.scalar(query.with_for_update(of=DockerSandbox).execution_options(populate_existing=True))
    if record is None:
        raise LookupError("沙箱实例不存在或已更换")
    return record


async def request_command_cancel(db: AsyncSession, uid: str, generation: str, command_id: str) -> None:
    """只登记指定命令的取消意图，终止与确认交给沙箱服务。"""
    record = await _lock_instance(db, uid, generation)
    command = await db.scalar(
        select(DockerCommand)
        .where(DockerCommand.run_id == record.run_id, DockerCommand.command_id == command_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if command is None:
        raise LookupError("命令不存在或已结束")
    command.cancel_requested = True
    await db.flush()


async def request_rebuild(db: AsyncSession, uid: str, generation: str) -> None:
    record = await _lock_instance(db, uid, generation)
    if record.cleanup_requested:
        return
    # 已请求取消的命令也必须等到实际回收后才可重建。
    busy = await db.scalar(select(DockerCommand.command_id).where(DockerCommand.run_id == record.run_id).limit(1))
    if busy or (await AgentRunRepository(db).check_run_stopped(record.run_id, worker_id=record.owner)).stopped:
        raise ValueError("仅可重建空闲且仍属于当前执行的实例")
    record.cleanup_requested = True
    await db.flush()
