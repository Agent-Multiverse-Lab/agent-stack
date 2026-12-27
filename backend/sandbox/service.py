"""校验 Run 租约并管理一次沙箱命令的执行。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import get_session_maker
from backend.infrastructure.database.models import AgentRun, AgentSession
from backend.sandbox import docker_runtime
from backend.sandbox.environment import redact_environment, validate_environment
from backend.sandbox.providers.base import SandboxProvider
from backend.sandbox.transport import MAX_OUTPUT_BYTES, SETUP_SECONDS, ExecutionRequest
from backend.services.agent_service.models.sandbox_settings import SandboxSettings
from backend.services.agent_service.repositories import AgentRunRepository
from backend.services.agent_service.repositories.sandbox_settings import SandboxLimits, effective_limits
from backend.services.workspace_service.paths import is_skill_view, skill_view_path, workspace_paths

if TYPE_CHECKING:
    from backend.sandbox.providers.cube.provider_service import SandboxProviderService
    from backend.sandbox.providers.docker.provider import DockerProvider

logger = logging.getLogger(__name__)


async def _session_settings(db: AsyncSession, request: ExecutionRequest) -> tuple[str | None, SandboxLimits]:
    """从已授权会话取挂载和本人偏好。缺少偏好用部署上限，缺少会话拒绝执行。"""
    result = await db.execute(
        select(AgentSession.workdir_path, SandboxSettings)
        .select_from(AgentSession)
        .join(AgentRun, AgentRun.agent_session_id == AgentSession.id)
        .outerjoin(SandboxSettings, SandboxSettings.uid == AgentSession.uid)
        .where(
            AgentRun.id == request.run_id,
            AgentSession.uid == request.uid,
            AgentSession.thread_id == request.thread_id,
            AgentSession.deleted_at.is_(None),
        )
    )
    row = result.one_or_none()
    if row is None:
        raise PermissionError("Sandbox session unavailable")
    return row.workdir_path, effective_limits(row.SandboxSettings)


async def _active(repo: AgentRunRepository, request: ExecutionRequest, *, lock: bool = False) -> bool:
    run = await repo.get_run(request.run_id, for_update=lock)
    if not run or run.agent_status != "running" or str(run.uid) != request.uid or str(run.thread_id) != request.thread_id:
        return False
    if request.skill_view and skill_view_path(request.uid, str(run.agent_id)).name != request.skill_dir:
        return False
    state = await repo.check_run_stopped(request.run_id, worker_id=request.owner)
    return not state.stopped


async def _authorized(request: ExecutionRequest) -> bool:
    async with get_session_maker()() as db:
        return await _active(AgentRunRepository(db), request)


@asynccontextmanager
async def _guard_start(request: ExecutionRequest, *, container_id: str | None = None):
    """与取消、终态写入按 Run 行锁排序。只覆盖启动握手，不等命令输出。"""
    async with get_session_maker().begin() as db:
        if not await _active(AgentRunRepository(db), request, lock=True):
            raise PermissionError("Run stopped before command start")
        if container_id is not None:
            await docker_runtime.assert_launch(db, request, container_id)
        yield db


async def execute(request: ExecutionRequest, *, provider: SandboxProvider, locks, claim: Callable[[], Awaitable[None]]) -> dict:
    validate_environment(request.environment)
    save = Path(config.save_dir).resolve()
    root = save / "skill-views" / request.uid if request.skill_view else save / "skills"
    _, skills = workspace_paths(request.uid, request.thread_id, root / request.skill_dir)
    if is_skill_view(skills, request.uid) != request.skill_view:
        raise ValueError("Invalid skill mount")
    # Docker 按 Run 隔离容器，名额由数据库协调。Cube 保持原来的用户锁。
    lock = nullcontext() if config.sandbox_provider == "docker" else locks.setdefault(request.uid, asyncio.Lock())
    async with asyncio.timeout(SETUP_SECONDS) as setup, lock:
        if not await _authorized(request):
            raise PermissionError("Inactive Run")
        async with AsyncExitStack() as stack:
            if config.sandbox_provider == "docker":
                docker = cast("DockerProvider", provider)
                async with _guard_start(request) as db:
                    entry = await docker_runtime.lock_entry(db, request.run_id)
                    if entry and entry.cleanup_requested:
                        raise RuntimeError("Docker sandbox is busy or awaiting cleanup")
                    workdir, limits = await _session_settings(db, request)
                    timeout = min(request.timeout, limits.execute_seconds)
                    launch = await stack.enter_async_context(
                        docker.prepare(
                            request.uid,
                            request.thread_id,
                            run_id=request.run_id,
                            owner=request.owner,
                            db=db,
                            workdir=workdir,
                            command_id=request.command_id,
                            expected_id=entry.container_id if entry else None,
                            skill_root=skills,
                            command=request.command,
                            environment=request.environment,
                            timeout=timeout,
                        )
                    )
                    # 持锁直到登记提交，避免空闲重建在发现容器和占用名额之间替换该实例。
                    await docker_runtime.reserve(db, request, launch.container_id, timeout)
                confirmed = True  # 未成功领取时可以直接退还名额。
                try:
                    if not await _authorized(request):
                        raise PermissionError("Run expired during sandbox preparation")
                    await claim()
                    setup.reschedule(None)
                    confirmed = False
                    result = await launch(_guard_start(request, container_id=launch.container_id))
                    confirmed = True
                finally:
                    # 连接断开或任务被取消时，不能假定进程已经退出。巡检会接管未确认的命令。
                    await docker_runtime.finish(request, launch.container_id, confirmed=confirmed)
            else:
                async with get_session_maker()() as db:
                    workdir, limits = await _session_settings(db, request)
                cube = cast("SandboxProviderService", provider)
                start = await stack.enter_async_context(
                    cube.prepare(
                        request.uid,
                        request.thread_id,
                        run_id=request.run_id,
                        workdir=workdir,
                        skill_root=skills,
                        command=request.command,
                        environment=request.environment,
                        timeout=min(request.timeout, limits.execute_seconds),
                        idle_timeout=limits.idle_seconds,
                    )
                )
                if not await _authorized(request):
                    raise PermissionError("Run expired during sandbox preparation")
                await claim()
                setup.reschedule(None)
                result = await start(_guard_start(request))
    data = redact_environment(result.output, request.environment).encode("utf-8")
    return {
        "command_id": request.command_id,
        "output": data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="ignore"),
        "exit_code": result.exit_code,
        "truncated": result.truncated or len(data) > MAX_OUTPUT_BYTES,
    }


async def cancel_pending_commands(provider: "DockerProvider") -> None:
    """数据库只负责登记。发信号和等待进程退出时不占用 Run 锁。"""
    from backend.sandbox.providers.docker.commands import stop_command

    limit = asyncio.Semaphore(8)

    async def stop(target: docker_runtime.StopTarget) -> None:
        try:
            async with limit:
                info = await provider.inspect_owned(target.run_id, target.container_id, target.owner)
                status = info["State"]["Status"] if info else None
                if status == "running":
                    await stop_command(provider.client, target.container_id, target.command_id)
                elif status not in {None, "created", "dead", "exited"}:
                    raise RuntimeError("Cannot confirm Docker command termination")
                # created 实例尚未运行用户进程。已提交的取消会阻止之后的 exec/start。
                await docker_runtime.confirm_stop(target, container_gone=status not in {"running", "created"})
        except Exception:
            logger.exception("Docker command cancellation failed for %s", target.command_id)

    await asyncio.gather(*(stop(target) for target in await docker_runtime.pending_stops()))


async def release_finished_sandboxes(provider: "DockerProvider", run_id: str | None = None) -> None:
    if run_id is None:
        containers = await provider.run_containers()
        async with get_session_maker()() as db:
            candidates = await AgentRunRepository(db).runtime_cleanup_ids(list(containers))
    else:
        candidates = [run_id]

    await release_candidates(provider, candidates)


async def release_candidates(provider: "DockerProvider", candidates: list[str]) -> None:
    for rid in candidates:
        try:
            async with get_session_maker().begin() as db:
                # 即便 Run 仍在执行，也先取同一行锁。允许回收被取消或失去租约的命令。
                run = await AgentRunRepository(db).lock_runtime_cleanup(rid)
                row = await docker_runtime.lock_entry(db, rid)
                if run is None and (row is None or not await docker_runtime.may_release(db, row)):
                    continue
                await provider.release(
                    rid,
                    container_id=row.container_id if row else None,
                    owner=row.owner if row else None,
                )
                if row is not None:
                    await db.delete(row)
                if run is not None:
                    run.runtime_cleanup_pending = False
        except Exception:
            logger.exception("Docker sandbox release failed for Run %s", rid)
