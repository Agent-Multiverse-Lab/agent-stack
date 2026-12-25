"""Docker 命令登记。所有变更依次锁 Run 和该 Run 唯一的沙箱。"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.models.docker_sandbox import DockerSandbox
from backend.agents.repositories import AgentRunRepository
from backend.database import get_session_maker
from backend.database.models import AgentRun, AgentRunExecution
from backend.sandbox.transport import ExecutionRequest


async def lock_entry(db: AsyncSession, run_id: str) -> DockerSandbox | None:
    return await db.get(DockerSandbox, run_id, with_for_update=True, populate_existing=True)


async def reserve(request: ExecutionRequest, container_id: str, timeout: int) -> None:
    """先提交执行记录，再允许发送 exec/start。执行结果不明时阻止下一条命令。"""
    async with get_session_maker().begin() as db:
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
        elif row.container_id != container_id or row.owner != request.owner or row.command_id or row.cleanup_requested:
            raise RuntimeError("Docker sandbox is busy or awaiting cleanup")
        row.command_id = request.command_id
        # Docker 客户端另有 8 秒握手和排空输出预算，超时后由巡检接管。
        row.deadline = datetime.now(UTC) + timedelta(seconds=timeout + 10)


async def finish(request: ExecutionRequest, container_id: str, *, confirmed: bool) -> None:
    """迟到的回执不能清除重试或重建后新命令的记录。"""
    async with get_session_maker().begin() as db:
        await AgentRunRepository(db).get_run(request.run_id, for_update=True)
        row = await lock_entry(db, request.run_id)
        if row is None or row.container_id != container_id or row.owner != request.owner or row.command_id != request.command_id:
            return
        if confirmed:
            row.command_id = None
            row.deadline = None
        else:
            row.cleanup_requested = True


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
                    DockerSandbox.deadline <= now,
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
    if row.cleanup_requested or (row.deadline and row.deadline <= datetime.now(UTC)):
        return True
    return (await AgentRunRepository(db).check_run_stopped(row.run_id, worker_id=row.owner)).stopped
