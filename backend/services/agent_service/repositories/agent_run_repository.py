import json
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.configs import config
from backend.infrastructure.database.models import AUDIT_MESSAGE_TYPES, AgentRun, AgentRunExecution, AgentSession, AgentTurn, Message

from .agent_run_execution_repository import AgentRunExecutionRepository
from .agent_turn_repository import AgentTurnRepository, get_turn_wait
from .cooperation_runtime import lock_run_root, occupied_slots
from .cooperation_settings import get_cooperation_limits

AGENT_RUN_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "yielded"}
)
# 持有租约、需要 reaper 关注的 Run 状态。
AGENT_RUN_LEASED_STATUSES = frozenset({"running", "cancel_requested"})
# 只有正常执行阶段需要周期性续租；cancel_requested 停止续租，保留最后一次
# 租约用于取消收尾，超时交给 reaper 收敛。
AGENT_RUN_RENEWABLE_STATUSES = frozenset({"running"})
# 默认租约 120 秒；Worker 每 30 秒续期一次，过期即视为执行者失联。
DEFAULT_RUN_LEASE_SECONDS = 120.0


@dataclass(frozen=True)
class RunStopState:
    """当前 worker 持有的 Run 是否应停止执行。

    `reason` 是稳定分类：not_found/terminal/cancel_requested/execution_missing/
    owner_mismatch/lease_expired。controller 只把非取消类原因视为 lease 丢失。
    """

    stopped: bool
    reason: str | None = None
    execution_id: str | None = None


@dataclass(frozen=True)
class RunTerminalResult:
    """Agent Run 写入终态的结果。"""

    run: AgentRun | None
    changed: bool


def _as_utc(value: datetime) -> datetime:
    """把 SQLite 取出的 naive 时间按 UTC 处理，便于与 aware 时间比较。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _audit_terminal_status(run_status: str) -> str:
    """把 Agent Run 终态映射为残留审计行的收敛终态。"""
    if run_status == "failed":
        return "failed"
    if run_status in {"cancelled", "interrupted"}:
        return "interrupted"
    return "abandoned"


def _require_runtime_cleanup(run: AgentRun) -> None:
    """Docker 容器属于单个 Run。Cube 共享环境由自己的会话生命周期管理。"""
    if config.sandbox_provider == "docker":
        run.runtime_cleanup_pending = True


def _cleanup_pending(thread_id):
    """分别使用未清理资源和开放轮次索引，避免巡检所有历史任务。"""
    run = aliased(AgentRun)
    turn = aliased(AgentTurn)
    resource = exists(select(run.id).where(run.thread_id == thread_id, run.runtime_cleanup_pending.is_(True)))
    checkpoint = exists(
        select(turn.id).join(run, run.id == turn.current_run_id).where(
            run.thread_id == thread_id, run.agent_status == "cancelled",
            turn.status == "cancel_requested", turn.finished_at.is_(None),
        )
    )
    unfinished = exists(select(run.id).where(run.thread_id == thread_id, run.checkpoint_cleanup_pending.is_(True)))
    return or_(resource, unfinished, checkpoint)


class AgentRunRepository:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.turns = AgentTurnRepository(session)
        self.agent_run_execution_repo = AgentRunExecutionRepository(session)

    async def get_run(self, run_id: str, *, for_update: bool = False) -> AgentRun | None:
        """按主键查询 Agent Run（仅供内部运行态使用，不校验用户归属与软删除）。"""
        if for_update:
            return await self._lock_update(run_id)
        result = await self.session.execute(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def cancel_requested_ids(self, run_ids: Sequence[str]) -> set[str]:
        result = await self.session.execute(
            select(AgentRun.id).where(AgentRun.id.in_(run_ids), AgentRun.agent_status == "cancel_requested")
        )
        return set(result.scalars())

    async def has_pending_cleanup(self, thread_id: str) -> bool:
        return bool(await self.session.scalar(select(_cleanup_pending(thread_id))))

    async def runtime_cleanup_ids(self, discovered: Sequence[str] = ()) -> list[str]:
        """补发持久待清理项。沙箱同时发现升级前已结束的旧容器。"""
        condition = AgentRun.runtime_cleanup_pending.is_(True)
        if discovered:
            condition = or_(condition, and_(
                AgentRun.id.in_(discovered), AgentRun.agent_status.in_(AGENT_RUN_TERMINAL_STATUSES),
            ))
        rows = await self.session.execute(select(AgentRun.id).where(condition).order_by(AgentRun.id))
        return list(rows.scalars())

    async def lock_runtime_cleanup(self, run_id: str) -> AgentRun | None:
        """在清理握手内保留行锁。旧通知不能删除重试已领取的容器。"""
        run = await self._lock_update(run_id)
        if run is None:
            return None
        if run.agent_status in AGENT_RUN_TERMINAL_STATUSES:
            return run
        if run.agent_status == "pending" and run.worker_id is None and run.runtime_cleanup_pending:
            return run
        return None

    async def get_run_by_request_id(self, request_id: str) -> AgentRun | None:
        """按 request_id 查询已有 Agent Run，用于创建幂等校验。"""
        if not request_id:
            return None
        result = await self.session.execute(
            select(AgentRun)
            .where(AgentRun.request_id == request_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def set_output_message(
        self,
        *,
        run_id: str,
        output_message_id: int,
        worker_id: str,
    ) -> AgentRun:
        """记录当前 Run 最新保存的输出 Message。"""
        run = await self.lock_for_output_update(run_id, worker_id=worker_id)
        run.output_message_id = output_message_id
        await self.session.flush()
        return run

    async def get_subagent_run_for_parent(
        self,
        *,
        run_id: str,
        parent_run_id: str,
    ) -> AgentRun | None:
        """按父 Run 同会话作用域（兼容 resume 后的新父 Run）查询子 Agent Run，并校验用户归属一致。"""

        creator_run = aliased(AgentRun)
        current_parent_run = aliased(AgentRun)
        result = await self.session.execute(
            select(AgentRun)
            .join(creator_run, creator_run.id == AgentRun.created_by_run_id)
            .join(
                current_parent_run,
                current_parent_run.agent_session_id == creator_run.agent_session_id,
            )
            .where(
                AgentRun.id == run_id,
                current_parent_run.id == parent_run_id,
                AgentRun.uid == creator_run.uid,
                creator_run.uid == current_parent_run.uid,
                AgentRun.run_type == "subagent",
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def create_run(
        self,
        *,
        run_id: str,
        thread_id: str,
        agent_session_id: int | str,
        uid: str,
        agent_slug: str,
        request_id: str,
        trigger_message_id: int | None,
        turn_id: str | None = None,
        agent_status: str = "pending",
        run_type: str = "chat",
        created_by_run_id: str | None = None,
        run_metadata: dict | None = None,
    ) -> AgentRun:
        """创建持久化 Agent Run。"""
        run = AgentRun(
            id=run_id,
            turn_id=turn_id,
            thread_id=thread_id,
            agent_session_id=int(agent_session_id),
            uid=uid,
            agent_id=agent_slug,
            request_id=request_id,
            trigger_message_id=trigger_message_id,
            run_type=run_type,
            agent_status=agent_status,
            created_by_run_id=created_by_run_id,
            run_metadata=deepcopy(run_metadata or {}),
        )
        self.session.add(run)
        await self.session.flush()
        return run

    async def get_user_run(
        self,
        *,
        run_id: str,
        uid: str,
        thread_id: str | None = None,
    ) -> AgentRun | None:
        """按用户归属查询未软删会话中的 Agent Run；传入 thread_id 时同时校验会话一致。"""

        conditions = [
            AgentRun.id == run_id,
            AgentRun.uid == uid,
            AgentSession.uid == uid,
            AgentSession.deleted_at.is_(None),
        ]
        if thread_id is not None:
            conditions.extend(
                [AgentRun.thread_id == thread_id, AgentSession.thread_id == thread_id]
            )
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .where(*conditions)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_agent_session_runs(
        self,
        *,
        run_ids: Sequence[str],
        agent_session_id: int,
    ) -> dict[str, AgentRun]:
        """批量读取一页消息在当前对话中关联的 Agent Run。"""
        if not run_ids:
            return {}

        result = await self.session.execute(
            select(AgentRun).where(
                AgentRun.id.in_(run_ids),
                AgentRun.agent_session_id == agent_session_id,
            )
        )
        runs = result.scalars().all()
        return {str(run.id): run for run in runs}

    async def has_active_for_agent_sessions(
        self,
        *,
        agent_session_ids: Sequence[int],
        uid: str,
    ) -> bool:
        """判断当前用户的一组对话是否仍有未终止或待恢复的 Run。"""
        if not agent_session_ids:
            return False

        resume_child = aliased(AgentRun)
        result = await self.session.execute(
            select(AgentRun.id)
            .outerjoin(
                resume_child,
                (resume_child.created_by_run_id == AgentRun.id)
                & (resume_child.run_type == "resume"),
            )
            .where(
                AgentRun.agent_session_id.in_(agent_session_ids),
                AgentRun.uid == uid,
                AgentRun.agent_status.not_in(AGENT_RUN_TERMINAL_STATUSES)
                | ((AgentRun.agent_status == "interrupted") & resume_child.id.is_(None)),
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def _lock_update(self, run_id: str) -> AgentRun | None:
        result = await self.session.execute(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def check_run_stopped(
        self,
        run_id: str,
        *,
        worker_id: str,
        now: datetime | None = None,
    ) -> RunStopState:
        """判断当前 worker 持有的 Run 是否已经停止或失去执行权。

        判定顺序：Run 不存在/终态 -> 没有开放 execution -> owner 不一致 ->
        execution 租约过期 -> 用户已请求取消。`cancel_requested` 不是终态，但
        worker 必须停止；调用方据此区分取消和 lease 丢失。
        """

        if not worker_id.strip():
            raise ValueError("worker_id 不能为空")
        current_time = now or datetime.now(UTC)
        run = await self.get_run(run_id)
        if run is None:
            return RunStopState(True, "not_found")
        if str(run.agent_status) in AGENT_RUN_TERMINAL_STATUSES:
            return RunStopState(True, "terminal")
        execution = await self.agent_run_execution_repo.get_active_execution(run_id)
        if execution is None:
            return RunStopState(True, "execution_missing")
        if run.worker_id != worker_id or execution.worker_id != worker_id:
            return RunStopState(True, "owner_mismatch", execution.id)
        if execution.lease_expires_at is None or _as_utc(execution.lease_expires_at) <= _as_utc(current_time):
            return RunStopState(True, "lease_expired", execution.id)
        if str(run.agent_status) == "cancel_requested":
            return RunStopState(True, "cancel_requested", execution.id)
        return RunStopState(False, None, execution.id)

    async def _lock_owned_run(
        self,
        run_id: str,
        *,
        worker_id: str,
    ) -> AgentRun | None:
        """通过 `_lock_update` 锁定 Run，并校验当前 worker 持有有效执行归属与租约。"""
        run = await self._lock_update(run_id)
        if run is None:
            return None
        if run.worker_id != worker_id or str(run.agent_status) not in {
            "running",
            "cancel_requested",
        }:
            raise RuntimeError(f"Agent Run 当前执行归属不匹配：{run_id}")
        execution = await self.agent_run_execution_repo.get_active_execution(
            run_id, worker_id=worker_id, for_update=True
        )
        if execution is not None:
            if (
                execution.lease_expires_at is None
                or _as_utc(execution.lease_expires_at) <= _as_utc(datetime.now(UTC))
            ):
                raise RuntimeError(f"Agent Run 当前执行租约已过期：{run_id}")
        else:
            # 兼容迁移前已认领的 Run：新认领一定会创建 execution，旧 Run 只校验
            # Run 级租约，避免滚动升级窗口内误伤正在收尾的执行。
            lease = getattr(run, "lease_expires_at", None)
            if lease is not None and _as_utc(lease) <= _as_utc(datetime.now(UTC)):
                raise RuntimeError(f"Agent Run 当前执行租约已过期：{run_id}")
        return run

    async def _lock_output_owner(self, run_id: str, worker_id: str) -> AgentRun | None:
        # 协作派发先锁会话再锁 Run。插入 Message 时外键会取会话 KEY SHARE，
        # 提前按同一顺序取得，避免审计持有 Run 时反向等待会话。
        await self.session.execute(
            select(AgentSession.id)
            .join(AgentRun, AgentRun.agent_session_id == AgentSession.id)
            .where(AgentRun.id == run_id)
            .with_for_update(of=AgentSession, read=True, key_share=True)
        )
        return await self._lock_owned_run(run_id, worker_id=worker_id)

    async def lock_for_output_update(
        self, run_id: str, *, worker_id: str
    ) -> AgentRun:
        """在消息事务内锁定 Run，只允许仍持有效 execution 租约的 owner 保存输出。"""
        run = await self._lock_output_owner(run_id, worker_id)
        if run is None:
            raise LookupError(f"Agent Run 不存在：{run_id}")
        return run

    async def record_run_manifest(
        self, run_id: str, *, worker_id: str, manifest: dict, fingerprint: str,
    ) -> None:
        """在有效租约下首次写入清单。重试时核对完整清单及指纹，禁止覆盖。"""
        run = await self.lock_for_output_update(run_id, worker_id=worker_id)
        metadata = dict(run.run_metadata or {})
        if "manifest" in metadata or "manifest_fingerprint" in metadata:
            if metadata.get("manifest_fingerprint") != fingerprint or metadata.get("manifest") != manifest:
                raise RuntimeError("本次 Run 的执行清单已变化，无法按原快照重试")
            return
        run.run_metadata = {**metadata, "manifest": deepcopy(manifest), "manifest_fingerprint": fingerprint}
        await self.session.flush()

    async def lock_output_persistence(
        self,
        run_id: str,
        *,
        uid: str,
        worker_id: str,
        agent_session_thread_id: str,
        request_id: str,
    ) -> AgentRun | None:
        """在审计写入前锁定并校验当前 execution 的完整因果边界。

        输出持久化前必须确认：Run 仍由当前 execution 的 owner 持有、execution
        租约未过期，且 thread/request 与本 Run 的归属一致。
        """
        if not worker_id.strip():
            raise ValueError("worker_id 不能为空")
        run = await self._lock_output_owner(run_id, worker_id)
        if run is None:
            return None
        if (
            run.uid != uid
            or run.thread_id != agent_session_thread_id
            or run.request_id != request_id
        ):
            raise ValueError("AgentRun 输出必须属于当前用户的同一 thread 和 request")
        if run.agent_session_id is None:
            raise ValueError("AgentRun 输出缺少 agent_session 归属")
        agent_session_result = await self.session.execute(
            select(AgentSession.id).where(
                AgentSession.id == run.agent_session_id,
                AgentSession.uid == uid,
                AgentSession.thread_id == agent_session_thread_id,
                AgentSession.deleted_at.is_(None),
            )
        )
        if agent_session_result.scalar_one_or_none() is None:
            raise ValueError("AgentRun 输出 thread 不属于当前用户")
        return run

    async def close_running_audit_messages(
        self, run_id: str, *, execution_status: str
    ) -> int:
        """按 Run 终态收敛残留的 running 审计消息。

        终态映射：failed 映射 failed，取消/中断映射 interrupted，成功终态仍未
        得到 finish 证明的行映射 abandoned。
        """
        if execution_status not in {"failed", "interrupted", "abandoned"}:
            raise ValueError(f"不支持的审计终态：{execution_status}")
        result = await self.session.execute(
            update(Message)
            .where(
                Message.agent_run_id == run_id,
                Message.execution_status == "running",
                Message.message_type.in_(AUDIT_MESSAGE_TYPES),
            )
            .values(
                execution_status=execution_status,
                # 保留已观察到的结束时间（如 tool-error），只补全缺失的。
                finished_at=func.coalesce(Message.finished_at, datetime.now(UTC)),
            )
        )
        return int(result.rowcount or 0)

    async def lock_user_run(
        self,
        *,
        run_id: str,
        uid: str,
        thread_id: str,
    ) -> AgentRun | None:
        """在行锁内按用户与会话归属锁定未软删会话中的 Agent Run。"""
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .where(
                AgentRun.id == run_id,
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentSession.uid == uid,
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
            )
            .with_for_update(of=AgentRun)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_resume_child(self, created_by_run_id: str) -> AgentRun | None:
        result = await self.session.execute(
            select(AgentRun)
            .where(
                AgentRun.created_by_run_id == created_by_run_id,
                AgentRun.run_type == "resume",
            )
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_latest_active_for_thread(
        self,
        *,
        uid: str,
        thread_id: str,
    ) -> AgentRun | None:
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                or_(
                    AgentRun.agent_status.not_in(AGENT_RUN_TERMINAL_STATUSES),
                    and_(
                        AgentRun.agent_status == "interrupted", AgentRun.error_type == "cooperation_wait",
                        AgentRun.run_metadata["next_run_id"].as_string().is_(None),
                    ),
                ),
                AgentSession.uid == uid,
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
            )
            .order_by(AgentRun.created_at.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_latest_top_level_for_thread(
        self,
        *,
        uid: str,
        thread_id: str,
    ) -> AgentRun | None:
        """查询当前会话最近一条顶层 chat/resume Run，用于派生等待区状态。"""
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentRun.run_type.in_(("chat", "resume")),
                AgentSession.uid == uid,
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
            )
            .order_by(
                AgentRun.created_at.desc(),
                func.coalesce(AgentRun.finished_at, AgentRun.created_at).desc(),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_pending_interaction_run(
        self,
        *,
        uid: str,
        thread_id: str,
    ) -> AgentRun | None:
        resume_child = aliased(AgentRun)
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .outerjoin(
                resume_child,
                (resume_child.created_by_run_id == AgentRun.id)
                & (resume_child.run_type == "resume"),
            )
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentRun.agent_status == "interrupted",
                or_(AgentRun.error_type.is_(None), AgentRun.error_type != "cooperation_wait"),
                AgentSession.uid == uid,
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
                resume_child.id.is_(None),
            )
            .order_by(AgentRun.created_at.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def suspend_for_turns(self, run_id: str, worker_id: str, groups: list[dict]) -> AgentRun:
        """供直接挂起入口使用。真实图执行通过 RunLifecycle 连同检查点一起结算。"""
        run = await self._lock_owned_run(run_id, worker_id=worker_id)
        if run is None or run.agent_status != "running" or not run.turn_id or not groups:
            raise RuntimeError("无法挂起当前 Run")
        turn = await self.turns.lock_turn(run.turn_id)
        if turn is None or turn.current_run_id != run.id or turn.status != "running":
            raise RuntimeError("等待条件不属于当前轮次")
        result = await self.set_agent_terminal(
            run_id, worker_id=worker_id, status="interrupted", error_type="cooperation_wait",
            error=json.dumps({"name": "cooperation_wait", "groups": groups}),
        )
        if not result.changed:
            raise RuntimeError("协作等待时已失去执行租约")
        return run

    async def set_running(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_seconds: float = DEFAULT_RUN_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> AgentRun | None:
        """在行锁内认领 Run，并为本次执行创建 execution。

        认领在 AgentRun 上留下当前 owner 快照，真正的执行权、心跳和租约写入
        `agent_run_execution`；Worker 执行期间必须周期性调用 `renew_lease`。
        """

        if not worker_id.strip():
            raise ValueError("worker_id 不能为空")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")

        root = await lock_run_root(self.session, run_id)
        if root is None or root.cooperation_stopped:
            return None
        run = await self._lock_update(run_id)
        if run is None:
            return None
        current_status = str(run.agent_status)
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            return run
        if run.worker_id is not None or current_status not in {
            "pending", "queued", "cancel_requested"
        }:
            return None

        if await self.has_pending_cleanup(str(run.thread_id)):
            return None
        if run.turn_id and not await self.session.scalar(select(AgentTurn.id).where(
            AgentTurn.id == run.turn_id, AgentTurn.agent_session_id == run.agent_session_id,
            AgentTurn.current_run_id == run.id, AgentTurn.finished_at.is_(None),
        )):
            return None
        wait = get_turn_wait(run)
        if wait and current_status == "pending" and not await self.turns.wait_ready(wait):
            return None

        # 名额按实际租约计算。等待和未认领状态不占名额，也不会消耗 execution 编号。
        metadata = dict(run.run_metadata or {})
        if current_status != "cancel_requested":
            limits = await get_cooperation_limits(self.session)
            if await occupied_slots(self.session, root) >= limits.max_cooperation_concurrency:
                metadata["cooperation_deferred_at"] = (now or datetime.now(UTC)).isoformat()
                run.run_metadata = metadata
                await self.session.flush()
                return None
        if metadata.pop("cooperation_deferred_at", None) is not None:
            run.run_metadata = metadata

        # 旧投递不能覆盖仍有效的执行。过期的开放执行由租约巡检判断有无外部副作用。
        if await self.agent_run_execution_repo.get_active_execution(run_id, for_update=True) is not None:
            return None
        current_time = now or datetime.now(UTC)
        execution = await self.agent_run_execution_repo.create_execution(
            run_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            now=current_time,
        )
        run.worker_id = worker_id
        if current_status != "cancel_requested":
            run.agent_status = "running"
        run.started_at = run.started_at or current_time
        run.heartbeat_at = execution.heartbeat_at
        run.lease_expires_at = execution.lease_expires_at
        run.error = None
        if wait:
            await self.turns.sync_run(run)
        run.error_type = None
        await self.session.flush()
        return run

    async def renew_lease(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_seconds: float = DEFAULT_RUN_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        """续租当前开放 execution；AgentRun 上的时间只做查询快照镜像。

        续租以 execution 的 owner 和到期时间为准；Run 级心跳/到期时间同步更新，
        便于现有查询与过期扫描使用。execution 不存在或不是当前 owner 时返回
        False，调用方必须停止执行。
        """

        if not worker_id.strip():
            raise ValueError("worker_id 不能为空")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")

        run = await self._lock_update(run_id)
        if (
            run is None
            or str(run.agent_status) not in AGENT_RUN_RENEWABLE_STATUSES
            or run.worker_id != worker_id
            or run.lease_expires_at is None
        ):
            return False
        execution = await self.agent_run_execution_repo.get_active_execution(run_id, worker_id=worker_id, for_update=True)
        # 行锁等待可能跨过到期时间，在取得两个锁后重新读时钟。
        current_time = now or datetime.now(UTC)
        if execution is None or _as_utc(run.lease_expires_at) <= _as_utc(current_time):
            return False
        if not await self.agent_run_execution_repo.renew_execution(
            execution.id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            now=current_time,
        ):
            return False
        run.heartbeat_at = execution.heartbeat_at
        run.lease_expires_at = execution.lease_expires_at
        await self.session.flush()
        return True

    async def stop_tree_run(
        self,
        run_id: str,
        *,
        current_time: datetime,
    ) -> str | None:
        """整树停止时，在 Run 行锁内收敛无主执行；只通知仍持有租约的 Worker。"""

        run = await self._lock_update(run_id)
        if run is not None and run.agent_status == "interrupted":
            if await self.get_resume_child(run_id) is not None:
                return None
        elif run is None or str(run.agent_status) in AGENT_RUN_TERMINAL_STATUSES:
            return None

        open_execution = await self.agent_run_execution_repo.get_active_execution(run_id, for_update=True)
        has_live_owner = (
            open_execution is not None
            and open_execution.lease_expires_at is not None
            and _as_utc(open_execution.lease_expires_at) > _as_utc(current_time)
        )

        if has_live_owner:
            run.agent_status = "cancel_requested"
            await self.turns.sync_run(run)
            return str(run.id)

        await self.agent_run_execution_repo.close_open_executions(
            run_id,
            status="cancelled",
            now=current_time,
        )
        if open_execution is not None or run.agent_status in AGENT_RUN_LEASED_STATUSES:
            _require_runtime_cleanup(run)
        run.agent_status = "cancelled"
        run.finished_at = current_time
        run.worker_id = None
        run.heartbeat_at = None
        run.lease_expires_at = None
        await self.close_running_audit_messages(
            run_id,
            execution_status=_audit_terminal_status("cancelled"),
        )
        await self.turns.sync_run(run)
        return None

    async def expired_lease_candidates(self, *, now: datetime | None = None) -> list[str]:
        """候选快照不持锁。巡检按 Run 独立提交，失败重试不回滚其他任务。"""
        current_time = now or datetime.now(UTC)
        candidate_ids = set(
            await self.agent_run_execution_repo.list_expired_run_ids(now=current_time)
        )
        lease_missing_or_expired = or_(
            AgentRun.lease_expires_at.is_(None),
            AgentRun.lease_expires_at <= current_time,
        )
        legacy = await self.session.execute(
            select(AgentRun.id).where(
                AgentRun.agent_status.in_(tuple(AGENT_RUN_LEASED_STATUSES)),
                lease_missing_or_expired,
            )
        )
        candidate_ids.update(str(run_id) for run_id in legacy.scalars().all())
        unclaimed_cancelled = await self.session.execute(
            select(AgentRun.id).where(
                AgentRun.agent_status == "cancel_requested",
                AgentRun.worker_id.is_(None),
            )
        )
        candidate_ids.update(
            str(run_id) for run_id in unclaimed_cancelled.scalars().all()
        )

        return sorted(candidate_ids)

    async def reconcile_expired_lease(self, run_id: str, *, now: datetime | None = None) -> AgentRun | None:
        """锁定后复查权属与租约，避免多个 Worker 重复结算同一次执行。"""
        current_time = now or datetime.now(UTC)
        run = await self._lock_update(run_id)
        if run is None:
            return None
        current_status = str(run.agent_status)
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            orphaned = await self.agent_run_execution_repo.close_open_executions(
                run_id,
                status="orphaned",
                error="Run was already terminal while its execution was open",
                error_type="OrphanedExecution",
                now=current_time,
            )
            if orphaned:
                _require_runtime_cleanup(run)
                await self.session.flush()
            return None

        open_execution = await self.agent_run_execution_repo.get_active_execution(run_id)
        # 候选是锁外查询得到的；锁到 Run 后复查 execution/lease，避免把
        # 刚续租成功的执行误判为过期。
        if (
            open_execution is not None
            and open_execution.lease_expires_at is not None
            and _as_utc(open_execution.lease_expires_at) > _as_utc(current_time)
        ):
            return None
        if (
            open_execution is None
            and run.lease_expires_at is not None
            and _as_utc(run.lease_expires_at) > _as_utc(current_time)
        ):
            return None
        if (
            open_execution is None
            and current_status not in AGENT_RUN_LEASED_STATUSES
        ):
            return None

        cancelled = current_status == "cancel_requested"
        failure_reason = "Worker lease expired before the run finished"
        await self.agent_run_execution_repo.close_open_executions(
            run_id,
            status="cancelled" if cancelled else "lease_expired",
            error=None if cancelled else failure_reason,
            error_type=None if cancelled else "LeaseExpired",
            now=current_time,
        )
        _require_runtime_cleanup(run)
        run.agent_status = "cancelled" if cancelled else "failed"
        run.finished_at = current_time
        run.worker_id = None
        run.heartbeat_at = None
        run.lease_expires_at = None
        if not cancelled:
            run.error = failure_reason
            run.error_type = "LeaseExpired"
        await self.close_running_audit_messages(
            run_id,
            execution_status=_audit_terminal_status(str(run.agent_status)),
        )
        await self.turns.sync_run(run)
        await self.session.flush()
        return run

    async def reconcile_expired_leases(self, *, now: datetime | None = None) -> list[AgentRun]:
        """供已有事务调用方批量结算。Worker 巡检使用逐条事务。"""
        runs = []
        for run_id in await self.expired_lease_candidates(now=now):
            run = await self.reconcile_expired_lease(run_id, now=now)
            if run is not None:
                runs.append(run)
        return runs

    async def recover_unclaimed_pending_runs(self) -> list[AgentRun]:
        """按原 Run ID 补投未认领的工作。长时间停机不会改变任务结论。"""
        root = aliased(AgentSession)
        result = await self.session.execute(
            select(AgentRun)
            .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
            .join(root, root.thread_id == func.coalesce(AgentSession.tree_root_thread_id, AgentSession.thread_id))
            .outerjoin(AgentTurn, AgentTurn.id == AgentRun.turn_id)
            .where(
                AgentRun.agent_status == "pending", AgentRun.worker_id.is_(None),
                AgentRun.uid == AgentSession.uid, AgentRun.thread_id == AgentSession.thread_id,
                AgentRun.agent_id == AgentSession.agent_id, AgentSession.deleted_at.is_(None),
                root.uid == AgentRun.uid, root.deleted_at.is_(None), root.cooperation_stopped.is_(False),
                or_(AgentRun.turn_id.is_(None), and_(
                    AgentTurn.agent_session_id == AgentRun.agent_session_id,
                    AgentTurn.current_run_id == AgentRun.id, AgentTurn.finished_at.is_(None),
                )),
                ~exists(select(AgentRunExecution.id).where(
                    AgentRunExecution.run_id == AgentRun.id, AgentRunExecution.finished_at.is_(None),
                )),
                ~_cleanup_pending(AgentRun.thread_id),
            )
            .order_by(AgentRun.created_at, AgentRun.id)
            .execution_options(populate_existing=True)
        )
        ready = []
        for run in result.scalars():
            wait = get_turn_wait(run)
            if not wait or await self.turns.wait_ready(wait):
                ready.append(run)
        return ready

    async def release_for_retry(self, run_id: str, *, worker_id: str) -> bool:
        """仅当前 execution 可以释放归属，供 ARQ 下一次重试重新领取。"""

        run = await self._lock_update(run_id)
        if run is None or run.worker_id != worker_id:
            return False
        if run.agent_status != "running" or run.lease_expires_at is None:
            return False

        execution = await self.agent_run_execution_repo.get_active_execution(run_id, worker_id=worker_id, for_update=True)
        current_time = datetime.now(UTC)
        if (
            execution is None or execution.lease_expires_at is None
            or _as_utc(execution.lease_expires_at) <= current_time
            or _as_utc(run.lease_expires_at) <= current_time
        ):
            return False
        await self.agent_run_execution_repo.close_execution(execution, status="retry_released", now=current_time)
        await self.close_running_audit_messages(run_id, execution_status="abandoned")
        _require_runtime_cleanup(run)
        run.agent_status = "pending"
        run.worker_id = None
        run.heartbeat_at = None
        run.lease_expires_at = None
        await self.session.flush()
        return True

    async def set_agent_terminal(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
        error_type: str | None = None,
        worker_id: str | None = None,
    ) -> RunTerminalResult:
        """写入 Run 终态，并关闭当前 execution。

        有 execution 时以 execution 的 owner 和租约作为 fencing；没有 execution 的
        旧 Run（迁移前已认领）退回 Run 级 owner/租约校验，保证滚动升级窗口。
        """

        if status not in AGENT_RUN_TERMINAL_STATUSES:
            raise ValueError(f"不支持的 Agent Run 终态：{status}")

        run = await self._lock_update(run_id)
        if run is None:
            return RunTerminalResult(None, False)
        current_status = str(run.agent_status)
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            await self.agent_run_execution_repo.close_open_executions(
                run_id,
                status="orphaned",
                error="Run was already terminal while its execution was open",
                error_type="OrphanedExecution",
                now=datetime.now(UTC),
            )
            return RunTerminalResult(run, False)
        if run.worker_id != worker_id:
            return RunTerminalResult(run, False)
        # 未认领的 Run 仅允许由入队失败路径写入失败终态。
        if worker_id is None and (
            current_status not in {"pending", "queued"} or status != "failed"
        ):
            return RunTerminalResult(run, False)

        execution = None
        if worker_id is not None:
            execution = await self.agent_run_execution_repo.get_active_execution(
                run_id,
                worker_id=worker_id,
                for_update=True,
            )
        current_time = datetime.now(UTC)
        if worker_id is not None:
            if execution is not None:
                if execution.lease_expires_at is None or _as_utc(execution.lease_expires_at) <= current_time:
                    return RunTerminalResult(run, False)
            else:
                lease = getattr(run, "lease_expires_at", None)
                if lease is not None and _as_utc(lease) <= current_time:
                    return RunTerminalResult(run, False)

        if current_status == "cancel_requested":
            status, error, error_type = "cancelled", None, None
        if status == "completed" and getattr(run, "turn_id", None):
            output = await self.session.scalar(
                select(Message.id).where(
                    Message.id == run.output_message_id,
                    Message.agent_run_id == run.id,
                    Message.agent_session_id == run.agent_session_id,
                    Message.role.in_(("ai", "assistant")),
                    func.coalesce(Message.message_type, 'text').not_in(AUDIT_MESSAGE_TYPES),
                )
            )
            if output is None:
                raise ValueError("完成前必须绑定当前 Run 和会话的有效回答")
        if status == "interrupted" and error is not None:
            interrupt_payload = json.loads(error)
            if not isinstance(interrupt_payload, dict):
                raise ValueError("interrupted 终态消息必须是 JSON 对象")
            run.run_metadata = {
                **dict(run.run_metadata or {}),
                "interrupt": interrupt_payload,
            }
        if get_turn_wait(run):
            run.run_metadata = {k: v for k, v in run.run_metadata.items() if k != "turn_wait"}
        if worker_id is not None:
            _require_runtime_cleanup(run)
        run.agent_status = status
        run.finished_at = current_time
        run.error = error
        run.error_type = error_type
        # 历史归属保留在 execution 上，当前 Run 不再由原 Worker 持有。
        run.worker_id = None
        run.heartbeat_at = None  # ty: ignore[invalid-assignment]
        run.lease_expires_at = None  # ty: ignore[invalid-assignment]
        if execution is not None:
            await self.agent_run_execution_repo.close_execution(
                execution,
                status=status,
                error=error,
                error_type=error_type,
                now=current_time,
            )
        else:
            await self.agent_run_execution_repo.close_open_executions(
                run_id,
                status=status,
                error=error,
                error_type=error_type,
                now=current_time,
            )
        # 终态 reconcile：同一事务内收敛残留的 running 审计行。
        await self.close_running_audit_messages(
            run_id, execution_status=_audit_terminal_status(status)
        )
        await self.turns.sync_run(run)
        await self.session.flush()
        return RunTerminalResult(run=run, changed=True)

    async def request_cancel(self, run_id: str) -> AgentRun | None:
        run = await self._lock_update(run_id)
        if run is None:
            return None
        current_status = str(run.agent_status)
        if current_status == "interrupted":
            if await self.get_resume_child(run_id) is None:
                run.agent_status = "cancelled"
                run.finished_at = datetime.now(UTC)
                await self.turns.sync_run(run)
                await self.session.flush()
            return run
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            return run

        if run.worker_id is None and current_status in {"pending", "queued"}:
            run.agent_status = "cancelled"
            run.finished_at = datetime.now(UTC)
            await self.close_running_audit_messages(run_id, execution_status="interrupted")
        else:
            run.agent_status = "cancel_requested"
        await self.turns.sync_run(run)
        await self.session.flush()
        return run
