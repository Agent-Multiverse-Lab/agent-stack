import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.database.models import AUDIT_MESSAGE_TYPES, AgentRun, Conversation, Message

from .agent_run_execution_repository import AgentRunExecutionRepository

AGENT_RUN_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted"}
)
# 持有租约、需要 reaper 关注的 Run 状态。
AGENT_RUN_LEASED_STATUSES = frozenset({"running", "cancel_requested"})
# 只有正常执行阶段需要周期性续租；cancel_requested 停止续租，保留最后一次
# 租约用于取消收尾，超时交给 reaper 收敛。
AGENT_RUN_RENEWABLE_STATUSES = frozenset({"running"})
# 默认租约 120 秒；Worker 每 30 秒续期一次，过期即视为执行者失联。
DEFAULT_RUN_LEASE_SECONDS = 120.0
# 未被 Worker 认领的 pending Run 超过 15 分钟视为派发超时。
DEFAULT_RUN_DISPATCH_TIMEOUT_SECONDS = 900.0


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
    """Agent Run 写入终态的结果，显式携带级联取消信号目标。"""

    run: AgentRun | None
    changed: bool
    cascaded_signal_run_ids: list[str] = field(default_factory=list)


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


class AgentRunRepository:
    def __init__(self, session: AsyncSession):
        self.session = session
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
                current_parent_run.conversation_id == creator_run.conversation_id,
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
        conversation_id: int | str,
        uid: str,
        agent_slug: str,
        request_id: str,
        trigger_message_id: int | None,
        agent_status: str = "pending",
        run_type: str = "chat",
        created_by_run_id: str | None = None,
        run_metadata: dict | None = None,
    ) -> AgentRun:
        """首个主 Run 创建 Turn。只从已锁定的数据库父行继承归属。"""
        turn_id = run_id
        if run_type in {"resume", "subagent"}:
            parent = await self._lock_update(created_by_run_id) if created_by_run_id else None
            if parent is None or parent.uid != uid:
                raise ValueError("Invalid Turn parent")
            if run_type == "resume":
                if parent.thread_id != thread_id or parent.agent_status != "interrupted" or parent.run_type == "subagent":
                    raise ValueError("Cannot resume this Turn")
            elif parent.agent_status != "running":
                raise ValueError("Cannot start a subagent after its parent stopped")
            turn_id = parent.turn_id
        run = AgentRun(
            id=run_id,
            turn_id=turn_id,
            thread_id=thread_id,
            conversation_id=int(conversation_id),
            uid=uid,
            agent_id=agent_slug,
            request_id=request_id,
            trigger_message_id=trigger_message_id,
            run_type=run_type,
            agent_status=agent_status,
            created_by_run_id=created_by_run_id,
            run_metadata=dict(run_metadata or {}),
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
            Conversation.uid == uid,
            Conversation.deleted_at.is_(None),
        ]
        if thread_id is not None:
            conditions.extend(
                [AgentRun.thread_id == thread_id, Conversation.thread_id == thread_id]
            )
        result = await self.session.execute(
            select(AgentRun)
            .join(Conversation, Conversation.id == AgentRun.conversation_id)
            .where(*conditions)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_conversation_runs(
        self,
        *,
        run_ids: Sequence[str],
        conversation_id: int,
    ) -> dict[str, AgentRun]:
        """批量读取一页消息在当前对话中关联的 Agent Run。"""
        if not run_ids:
            return {}

        result = await self.session.execute(
            select(AgentRun).where(
                AgentRun.id.in_(run_ids),
                AgentRun.conversation_id == conversation_id,
            )
        )
        runs = result.scalars().all()
        return {str(run.id): run for run in runs}

    async def has_active_for_conversations(
        self,
        *,
        conversation_ids: Sequence[int],
        uid: str,
    ) -> bool:
        """判断当前用户的一组对话是否仍有未终止或待恢复的 Run。"""
        if not conversation_ids:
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
                AgentRun.conversation_id.in_(conversation_ids),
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
        execution = await self.agent_run_execution_repo.open(run_id)
        if execution is None:
            return RunStopState(True, "execution_missing")
        if run.worker_id != worker_id or execution.worker_id != worker_id:
            return RunStopState(True, "owner_mismatch", execution.id)
        if execution.lease_expires_at is None or _as_utc(execution.lease_expires_at) <= _as_utc(current_time):
            return RunStopState(True, "lease_expired", execution.id)
        if str(run.agent_status) == "cancel_requested":
            return RunStopState(True, "cancel_requested", execution.id)
        if str(getattr(run, "run_type", "chat")) == "subagent":
            created_by_run_id = getattr(run, "created_by_run_id", None)
            parent_run = (
                await self.get_run(str(created_by_run_id))
                if created_by_run_id
                else None
            )
            if parent_run is None or str(parent_run.agent_status) in (
                AGENT_RUN_TERMINAL_STATUSES | {"cancel_requested"}
            ):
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
        execution = await self.agent_run_execution_repo.open(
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

    async def lock_for_output_update(
        self, run_id: str, *, worker_id: str
    ) -> AgentRun:
        """在消息事务内锁定 Run，只允许仍持有效 execution 租约的 owner 保存输出。"""
        run = await self._lock_owned_run(run_id, worker_id=worker_id)
        if run is None:
            raise LookupError(f"Agent Run 不存在：{run_id}")
        return run

    async def lock_output_persistence(
        self,
        run_id: str,
        *,
        uid: str,
        worker_id: str,
        conversation_thread_id: str,
        request_id: str,
    ) -> AgentRun | None:
        """在审计写入前锁定并校验当前 execution 的完整因果边界。

        输出持久化前必须确认：Run 仍由当前 execution 的 owner 持有、execution
        租约未过期，且 thread/request 与本 Run 的归属一致。
        """
        if not worker_id.strip():
            raise ValueError("worker_id 不能为空")
        run = await self._lock_owned_run(run_id, worker_id=worker_id)
        if run is None:
            return None
        if (
            run.uid != uid
            or run.thread_id != conversation_thread_id
            or run.request_id != request_id
        ):
            raise ValueError("AgentRun 输出必须属于当前用户的同一 thread 和 request")
        if run.conversation_id is None:
            raise ValueError("AgentRun 输出缺少 conversation 归属")
        conversation_result = await self.session.execute(
            select(Conversation.id).where(
                Conversation.id == run.conversation_id,
                Conversation.uid == uid,
                Conversation.thread_id == conversation_thread_id,
                Conversation.deleted_at.is_(None),
            )
        )
        if conversation_result.scalar_one_or_none() is None:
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
            .join(Conversation, Conversation.id == AgentRun.conversation_id)
            .where(
                AgentRun.id == run_id,
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                Conversation.uid == uid,
                Conversation.thread_id == thread_id,
                Conversation.deleted_at.is_(None),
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
            .join(Conversation, Conversation.id == AgentRun.conversation_id)
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentRun.agent_status.not_in(AGENT_RUN_TERMINAL_STATUSES),
                Conversation.uid == uid,
                Conversation.thread_id == thread_id,
                Conversation.deleted_at.is_(None),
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
            .join(Conversation, Conversation.id == AgentRun.conversation_id)
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentRun.run_type.in_(("chat", "resume")),
                Conversation.uid == uid,
                Conversation.thread_id == thread_id,
                Conversation.deleted_at.is_(None),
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
            .join(Conversation, Conversation.id == AgentRun.conversation_id)
            .outerjoin(
                resume_child,
                (resume_child.created_by_run_id == AgentRun.id)
                & (resume_child.run_type == "resume"),
            )
            .where(
                AgentRun.uid == uid,
                AgentRun.thread_id == thread_id,
                AgentRun.agent_status == "interrupted",
                Conversation.uid == uid,
                Conversation.thread_id == thread_id,
                Conversation.deleted_at.is_(None),
                resume_child.id.is_(None),
            )
            .order_by(AgentRun.created_at.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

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

        current_time = now or datetime.now(UTC)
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

        if str(getattr(run, "run_type", "chat")) == "subagent":
            created_by_run_id = getattr(run, "created_by_run_id", None)
            parent_run = (
                await self.get_run(str(created_by_run_id))
                if created_by_run_id
                else None
            )
            if parent_run is None or str(parent_run.agent_status) in (
                AGENT_RUN_TERMINAL_STATUSES | {"cancel_requested"}
            ):
                current_status = "cancel_requested"
                run.agent_status = "cancel_requested"

        # 正常路径不应存在开放 execution；若存在，说明上次执行没有正常收口，
        # 先以 lease_expired 结束它，再创建新 execution。
        stale = await self.agent_run_execution_repo.open(run_id, for_update=True)
        if stale is not None:
            await self.agent_run_execution_repo.close(
                stale,
                status="lease_expired",
                error="Execution was still open when a new owner claimed the run",
                error_type="LeaseExpired",
                now=current_time,
            )

        execution = await self.agent_run_execution_repo.claim(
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

        current_time = now or datetime.now(UTC)
        run = await self._lock_update(run_id)
        if (
            run is None
            or str(run.agent_status) not in AGENT_RUN_RENEWABLE_STATUSES
            or run.worker_id != worker_id
            or run.lease_expires_at is None
        ):
            return False
        if _as_utc(run.lease_expires_at) <= _as_utc(current_time):
            return False

        execution = await self.agent_run_execution_repo.open(run_id, worker_id=worker_id, for_update=True)
        if execution is None:
            return False
        if not await self.agent_run_execution_repo.renew(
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

    async def _cancel_or_signal_subagent(
        self,
        child_id: str,
        *,
        current_time: datetime,
        terminate_claimed: bool,
    ) -> tuple[AgentRun | None, str | None]:
        """在行锁内收敛单个活跃 subagent 子 Run。"""

        child_run = await self._lock_update(child_id)
        if (
            child_run is None
            or str(child_run.agent_status) in AGENT_RUN_TERMINAL_STATUSES
        ):
            return None, None

        has_live_owner = False
        if not terminate_claimed:
            open_execution = await self.agent_run_execution_repo.open(child_id, for_update=True)
            has_live_owner = (
                open_execution is not None
                and open_execution.lease_expires_at is not None
                and _as_utc(open_execution.lease_expires_at) > _as_utc(current_time)
            )

        if has_live_owner:
            child_run.agent_status = "cancel_requested"
            return child_run, str(child_run.id)

        await self.agent_run_execution_repo.close_open(
            child_id,
            status="cancelled",
            now=current_time,
        )
        child_run.agent_status = "cancelled"
        child_run.finished_at = current_time
        child_run.worker_id = None
        child_run.heartbeat_at = None
        child_run.lease_expires_at = None
        await self.close_running_audit_messages(
            child_id,
            execution_status=_audit_terminal_status("cancelled"),
        )
        return child_run, None

    async def cascade_cancel_descendants(
        self,
        created_by_run_ids: Sequence[str],
        *,
        now: datetime | None = None,
        terminate_claimed: bool = False,
        _flush: bool = True,
    ) -> list[str]:
        """顺着 created_by_run_id 向下级联取消未终止的 subagent 子 Run。"""

        current_time = now or datetime.now(UTC)
        frontier = sorted(
            {str(parent_id) for parent_id in created_by_run_ids if parent_id}
        )
        if not frontier:
            return []

        signal_run_ids: list[str] = []
        changed = False
        seen: set[str] = set(frontier)
        while frontier:
            # 已结束的子 Run 下面也可能挂着仍在执行的孙级任务。
            parent = aliased(AgentRun)
            result = await self.session.execute(
                select(AgentRun.id, AgentRun.agent_status)
                .join(parent, (parent.id == AgentRun.created_by_run_id) & (parent.uid == AgentRun.uid))
                .where(parent.id.in_(frontier), AgentRun.run_type == "subagent")
                .order_by(AgentRun.id)
            )
            frontier = []
            # 先锁住并停止本层，再查询下一层，避免漏掉并发新建的孙级 Run。
            for child_id, status in result.all():
                if child_id in seen:
                    continue
                seen.add(child_id)
                frontier.append(child_id)
                if status in AGENT_RUN_TERMINAL_STATUSES:
                    continue
                child_run, signal_id = await self._cancel_or_signal_subagent(
                    child_id,
                    current_time=current_time,
                    terminate_claimed=terminate_claimed,
                )
                if child_run is not None:
                    changed = True
                if signal_id is not None:
                    signal_run_ids.append(signal_id)

        if _flush and changed:
            await self.session.flush()
        return signal_run_ids

    async def reconcile_expired_leases(
        self,
        *,
        now: datetime | None = None,
        terminate_active: bool = False,
    ) -> tuple[list[AgentRun], list[str]]:
        """把租约过期的开放 execution / Run 收敛为失败或取消终态，并级联清理孤儿子 Run。

        `terminate_active=True` 用于 Worker 启动（重部署/重启），将所有仍在执行中的
        主 Agent 及子 Agent 立即终止收口，不等待租约自然到期。
        """

        current_time = now or datetime.now(UTC)
        if terminate_active:
            candidate_ids = set(await self.agent_run_execution_repo.list_open_run_ids())
            active = await self.session.execute(
                select(AgentRun.id).where(
                    AgentRun.agent_status.in_(tuple(AGENT_RUN_LEASED_STATUSES))
                )
            )
            candidate_ids.update(str(run_id) for run_id in active.scalars().all())
        else:
            candidate_ids = set(
                await self.agent_run_execution_repo.list_expired_run_ids(now=current_time)
            )
            legacy = await self.session.execute(
                select(AgentRun.id).where(
                    AgentRun.agent_status.in_(tuple(AGENT_RUN_LEASED_STATUSES)),
                    AgentRun.worker_id.is_not(None),
                    AgentRun.lease_expires_at.is_not(None),
                    AgentRun.lease_expires_at <= current_time,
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

        runs: list[AgentRun] = []
        reconciled_ids: set[str] = set()
        for run_id in sorted(candidate_ids):
            run = await self._lock_update(run_id)
            if run is None:
                continue
            current_status = str(run.agent_status)
            if current_status in AGENT_RUN_TERMINAL_STATUSES:
                await self.agent_run_execution_repo.close_open(
                    run_id,
                    status="orphaned",
                    error="Run was already terminal while its execution was open",
                    error_type="OrphanedExecution",
                    now=current_time,
                )
                continue

            open_execution = await self.agent_run_execution_repo.open(run_id)
            if not terminate_active:
                # 候选是锁外查询得到的；锁到 Run 后复查 execution/lease，避免把
                # 刚续租成功的执行误判为过期。
                if (
                    open_execution is not None
                    and open_execution.lease_expires_at is not None
                    and _as_utc(open_execution.lease_expires_at) > _as_utc(current_time)
                ):
                    continue
                if (
                    open_execution is None
                    and run.lease_expires_at is not None
                    and _as_utc(run.lease_expires_at) > _as_utc(current_time)
                ):
                    continue
                if (
                    open_execution is None
                    and run.worker_id is None
                    and current_status != "cancel_requested"
                ):
                    continue

            is_subagent = str(getattr(run, "run_type", "chat")) == "subagent"
            cancelled = current_status == "cancel_requested" or (
                terminate_active and is_subagent
            )
            failure_reason = (
                "Worker restarted before the run finished"
                if terminate_active
                else "Worker lease expired before the run finished"
            )
            await self.agent_run_execution_repo.close_open(
                run_id,
                status="cancelled" if cancelled else "lease_expired",
                error=None if cancelled else failure_reason,
                error_type=None if cancelled else "LeaseExpired",
                now=current_time,
            )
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
            runs.append(run)
            reconciled_ids.add(str(run.id))

        # 结束所有父 Leader Run 已终止或取消请求中的 subagent 子 Run。
        parent_run = aliased(AgentRun)
        orphan_query = (
            select(AgentRun.id)
            .outerjoin(parent_run, parent_run.id == AgentRun.created_by_run_id)
            .where(
                AgentRun.run_type == "subagent",
                AgentRun.agent_status.not_in(AGENT_RUN_TERMINAL_STATUSES),
                (
                    parent_run.id.is_(None)
                    | parent_run.agent_status.in_(
                        tuple(AGENT_RUN_TERMINAL_STATUSES | {"cancel_requested"})
                    )
                ),
            )
        )
        orphan_ids = sorted(
            str(rid)
            for rid in (await self.session.execute(orphan_query)).scalars().all()
        )
        signal_run_ids: list[str] = []
        for child_id in orphan_ids:
            child_run, signal_id = await self._cancel_or_signal_subagent(
                child_id,
                current_time=current_time,
                terminate_claimed=terminate_active,
            )
            if child_run is not None and str(child_run.id) not in reconciled_ids:
                runs.append(child_run)
                reconciled_ids.add(str(child_run.id))
            if signal_id is not None:
                signal_run_ids.append(signal_id)

        if runs:
            await self.session.flush()
        return runs, signal_run_ids

    async def recover_unclaimed_pending_runs(
        self,
        *,
        now: datetime | None = None,
        dispatch_timeout_seconds: float = DEFAULT_RUN_DISPATCH_TIMEOUT_SECONDS,
    ) -> tuple[list[AgentRun], list[AgentRun]]:
        """扫描未认领的 pending Run：超时收敛为 failed，未超时返回供补投。"""

        current_time = now or datetime.now(UTC)
        unclaimed = await self.session.execute(
            select(AgentRun.id).where(
                AgentRun.agent_status == "pending",
                AgentRun.worker_id.is_(None),
            )
        )
        candidate_ids = sorted(str(run_id) for run_id in unclaimed.scalars().all())
        requeue_runs: list[AgentRun] = []
        timed_out_runs: list[AgentRun] = []
        dirty = False

        for run_id in candidate_ids:
            run = await self._lock_update(run_id)
            if (
                run is None
                or str(run.agent_status) != "pending"
                or run.worker_id is not None
            ):
                continue
            open_execution = await self.agent_run_execution_repo.open(run_id)
            if open_execution is not None:
                continue

            if str(getattr(run, "run_type", "chat")) == "subagent":
                created_by_run_id = getattr(run, "created_by_run_id", None)
                parent_run = (
                    await self.get_run(str(created_by_run_id))
                    if created_by_run_id
                    else None
                )
                if parent_run is None or str(parent_run.agent_status) in (
                    AGENT_RUN_TERMINAL_STATUSES | {"cancel_requested"}
                ):
                    run.agent_status = "cancelled"
                    run.finished_at = current_time
                    await self.close_running_audit_messages(
                        run_id,
                        execution_status=_audit_terminal_status("cancelled"),
                    )
                    dirty = True
                    continue

            created_at = getattr(run, "created_at", None)
            if (
                created_at is not None
                and (_as_utc(current_time) - _as_utc(created_at)).total_seconds()
                >= dispatch_timeout_seconds
            ):
                run.agent_status = "failed"
                run.finished_at = current_time
                run.error = "Agent Run dispatch timed out before a worker claimed it"
                run.error_type = "DispatchTimeout"
                timed_out_runs.append(run)
                dirty = True
            else:
                requeue_runs.append(run)

        if dirty:
            await self.session.flush()
        return requeue_runs, timed_out_runs

    async def release_for_retry(self, run_id: str, *, worker_id: str) -> bool:
        """仅当前 execution 可以释放归属，供 ARQ 下一次重试重新领取。"""

        run = await self._lock_update(run_id)
        if run is None or run.worker_id != worker_id:
            return False
        if str(run.agent_status) not in {"running", "cancel_requested"}:
            return False

        current_time = datetime.now(UTC)
        execution = await self.agent_run_execution_repo.open(run_id, worker_id=worker_id, for_update=True)
        if execution is not None:
            await self.agent_run_execution_repo.close(
                execution,
                status="retry_released",
                now=current_time,
            )
        if str(run.agent_status) == "running":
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

        current_time = datetime.now(UTC)
        run = await self._lock_update(run_id)
        if run is None:
            return RunTerminalResult(None, False)
        current_status = str(run.agent_status)
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            await self.agent_run_execution_repo.close_open(
                run_id,
                status="orphaned",
                error="Run was already terminal while its execution was open",
                error_type="OrphanedExecution",
                now=current_time,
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
            execution = await self.agent_run_execution_repo.open(
                run_id,
                worker_id=worker_id,
                for_update=True,
            )
            if execution is not None:
                if (
                    execution.lease_expires_at is None
                    or _as_utc(execution.lease_expires_at) <= _as_utc(current_time)
                ):
                    return RunTerminalResult(run, False)
            else:
                lease = getattr(run, "lease_expires_at", None)
                if lease is not None and _as_utc(lease) <= _as_utc(current_time):
                    return RunTerminalResult(run, False)

        # 持锁确认取消先提交时，迟到的正常完成、失败或中断不能覆盖取消。
        if current_status == "cancel_requested":
            status, error, error_type = "cancelled", None, None
        if status == "interrupted" and error is not None:
            interrupt_payload = json.loads(error)
            if not isinstance(interrupt_payload, dict):
                raise ValueError("interrupted 终态消息必须是 JSON 对象")
            run.run_metadata = {
                **dict(run.run_metadata or {}),
                "interrupt": interrupt_payload,
            }
        run.agent_status = status  # ty: ignore[invalid-assignment]
        run.finished_at = current_time  # ty: ignore[invalid-assignment]
        run.error = error  # ty: ignore[invalid-assignment]
        run.error_type = error_type  # ty: ignore[invalid-assignment]
        # 终态即释放租约，避免过期收敛重复处理同一个 Run。
        run.heartbeat_at = None  # ty: ignore[invalid-assignment]
        run.lease_expires_at = None  # ty: ignore[invalid-assignment]
        if execution is not None:
            await self.agent_run_execution_repo.close(
                execution,
                status=status,
                error=error,
                error_type=error_type,
                now=current_time,
            )
        else:
            await self.agent_run_execution_repo.close_open(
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
        cascaded_signal_run_ids: list[str] = []
        if str(getattr(run, "run_type", "chat")) != "subagent":
            cascaded_signal_run_ids = await self.cascade_cancel_descendants(
                [run_id],
                now=current_time,
                _flush=False,
            )
        await self.session.flush()
        return RunTerminalResult(
            run=run,
            changed=True,
            cascaded_signal_run_ids=cascaded_signal_run_ids,
        )

    async def request_cancel(self, run_id: str) -> AgentRun | None:
        run = await self._lock_update(run_id)
        if run is None:
            return None
        current_status = str(run.agent_status)
        if current_status == "interrupted":
            if await self.get_resume_child(run_id) is None:
                run.agent_status = "cancelled"
                run.finished_at = datetime.now(UTC)
                await self.session.flush()
            return run
        if current_status in AGENT_RUN_TERMINAL_STATUSES:
            return run

        run.agent_status = "cancel_requested"
        await self.session.flush()
        return run
