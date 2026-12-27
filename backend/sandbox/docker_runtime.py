"""Docker 命令登记。多表变更依次锁 Run、沙箱和命令。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import get_session_maker
from backend.infrastructure.database.models import AgentRun, AgentRunExecution
from backend.sandbox.transport import ExecutionRequest
from backend.services.agent_service.models.docker_sandbox import DockerCommand, DockerSandbox
from backend.services.agent_service.repositories import AgentRunRepository


async def lock_entry(db: AsyncSession, run_id: str) -> DockerSandbox | None:
    return await db.get(DockerSandbox, run_id, with_for_update=True, populate_existing=True)


async def reserve(db: AsyncSession, request: ExecutionRequest, container_id: str, timeout: int) -> None:
    """在准备容器的同一事务内登记名额。调用方提交后才能领取 Redis 请求。"""
    from backend.sandbox.providers.docker.provider import DockerCapacityError

    repo = AgentRunRepository(db)
    run = await repo.get_run(request.run_id, for_update=True)
    if run is None or run.uid != request.uid or run.thread_id != request.thread_id or run.agent_status != "running":
        raise PermissionError("Inactive Docker execution")
    if run.worker_id != request.owner or (await repo.check_run_stopped(request.run_id, worker_id=request.owner)).stopped:
        raise PermissionError("Lost Docker execution lease")
    row = await lock_entry(db, request.run_id)
    if row is None:
        row = DockerSandbox(run_id=request.run_id, container_id=container_id, owner=request.owner)
        db.add(row)
        await db.flush()
    elif row.container_id != container_id or row.owner != request.owner or row.cleanup_requested:
        raise RuntimeError("Docker sandbox changed or awaiting cleanup")
    count = await db.scalar(select(func.count()).select_from(DockerCommand).where(DockerCommand.run_id == request.run_id))
    if (count or 0) >= config.sandbox_container_max_execs:
        raise DockerCapacityError("当前 Docker 容器的并行命令已达上限，请稍后重试")
    # 包含 Docker 客户端握手和输出排空的额外预算。
    deadline = datetime.now(UTC) + timedelta(seconds=timeout + 10)
    db.add(DockerCommand(run_id=request.run_id, command_id=request.command_id, deadline=deadline))


async def _lock_command(db: AsyncSession, run_id: str, command_id: str) -> DockerCommand | None:
    return await db.scalar(select(DockerCommand).where(DockerCommand.run_id == run_id, DockerCommand.command_id == command_id).with_for_update())


async def assert_launch(db: AsyncSession, request: ExecutionRequest, container_id: str) -> None:
    """调用方已锁定有效 Run。在 Docker exec/start 发出前复查命令是否仍可执行。"""
    row = await lock_entry(db, request.run_id)
    if row is None or row.container_id != container_id or row.owner != request.owner or row.cleanup_requested:
        raise PermissionError("Docker sandbox changed before command start")
    command = await _lock_command(db, request.run_id, request.command_id)
    if command is None or command.cancel_requested or command.deadline <= datetime.now(UTC):
        raise PermissionError("Docker command cancelled or expired before start")


async def finish(request: ExecutionRequest, container_id: str, *, confirmed: bool) -> None:
    """迟到的回执只能影响原容器的原命令。断流后保留名额直到确认进程退出。"""
    async with get_session_maker().begin() as db:
        await AgentRunRepository(db).get_run(request.run_id, for_update=True)
        row = await lock_entry(db, request.run_id)
        if row is None or row.container_id != container_id or row.owner != request.owner:
            return
        command = await _lock_command(db, request.run_id, request.command_id)
        if command is not None:
            if confirmed:
                await db.delete(command)
            else:
                command.cancel_requested = True


async def cancel_request(request: ExecutionRequest) -> None:
    """调用方撤销 Redis 请求后，补偿已经领取的命令。"""
    async with get_session_maker().begin() as db:
        run = await AgentRunRepository(db).get_run(request.run_id, for_update=True)
        if run is None or run.uid != request.uid or run.thread_id != request.thread_id:
            return
        row = await lock_entry(db, request.run_id)
        if row is not None and row.owner == request.owner:
            command = await _lock_command(db, request.run_id, request.command_id)
            if command is not None:
                command.cancel_requested = True


@dataclass(frozen=True, slots=True)
class StopTarget:
    run_id: str
    generation: str
    container_id: str
    owner: str
    command_id: str


async def pending_stops() -> list[StopTarget]:
    """在发出停止信号前提交取消标记，阻止尚未启动的命令进入 exec/start。"""
    async with get_session_maker().begin() as db:
        rows = await db.execute(
            select(DockerSandbox, DockerCommand)
            .join(DockerCommand, DockerCommand.run_id == DockerSandbox.run_id)
            .where(DockerSandbox.cleanup_requested.is_(False), or_(DockerCommand.cancel_requested.is_(True), DockerCommand.deadline <= datetime.now(UTC)))
            .with_for_update(of=DockerCommand, skip_locked=True)
        )
        targets = []
        for row, command in rows:
            command.cancel_requested = True
            targets.append(StopTarget(row.run_id, row.generation, row.container_id, row.owner, command.command_id))
        return targets


async def confirm_stop(target: StopTarget, *, container_gone: bool) -> None:
    async with get_session_maker().begin() as db:
        await AgentRunRepository(db).get_run(target.run_id, for_update=True)
        row = await lock_entry(db, target.run_id)
        if row is None or row.generation != target.generation or row.container_id != target.container_id or row.owner != target.owner:
            return
        command = await _lock_command(db, target.run_id, target.command_id)
        if command and command.cancel_requested:
            if container_gone:
                row.cleanup_requested = True
            else:
                await db.delete(command)


async def due_ids() -> list[str]:
    """只扫描尚未回收的记录。停机时丢失的取消和命令结束通知均可恢复。"""
    now = datetime.now(UTC)
    async with get_session_maker()() as db:
        result = await db.execute(
            select(DockerSandbox.run_id)
            .outerjoin(AgentRun, AgentRun.id == DockerSandbox.run_id)
            .outerjoin(AgentRunExecution, (AgentRunExecution.run_id == AgentRun.id) & (AgentRunExecution.worker_id == DockerSandbox.owner) & (AgentRunExecution.finished_at.is_(None)))
            .where(
                or_(
                    AgentRunExecution.id.is_(None),
                    AgentRunExecution.lease_expires_at <= now,
                    DockerSandbox.cleanup_requested.is_(True),
                    AgentRun.id.is_(None),
                    AgentRun.agent_status != "running",
                    AgentRun.worker_id.is_(None),
                    AgentRun.worker_id != DockerSandbox.owner,
                    AgentRun.lease_expires_at <= now,
                )
            )
        )
        return list(result.scalars())


async def may_release(db: AsyncSession, row: DockerSandbox) -> bool:
    """重新校验候选，绝不凭旧的扫描结果或通知删除一个仍有效的容器。"""
    if row.cleanup_requested:
        return True
    return (await AgentRunRepository(db).check_run_stopped(row.run_id, worker_id=row.owner)).stopped
