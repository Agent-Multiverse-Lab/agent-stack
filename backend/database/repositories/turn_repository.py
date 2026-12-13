"""Turn 由首条 chat、历次 resume 和子 Run 组成。状态从同一份 SQL 事实派生。"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.database.models import AgentRun


@dataclass(frozen=True)
class SandboxScope:
    turn_id: str
    owner_id: str
    uid: str

    @classmethod
    def for_run(cls, run: AgentRun) -> "SandboxScope":
        owner = run.id if run.run_type == "subagent" else run.turn_id
        return cls(run.turn_id, owner, run.uid)


class TurnRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def reserve(self, scope: SandboxScope, backend: str) -> None:
        """创建前登记，即使进程在收到创建响应前退出也能发现并重试回收。"""
        result = await self.session.execute(
            update(AgentRun)
            .where(
                AgentRun.id == scope.owner_id,
                AgentRun.turn_id == scope.turn_id,
                AgentRun.uid == scope.uid,
                or_(AgentRun.sandbox_backend.is_(None), AgentRun.sandbox_backend == backend),
            )
            .values(sandbox_backend=backend)
        )
        if result.rowcount != 1:
            raise PermissionError("Invalid sandbox owner or provider change")

    async def released(self, scope: SandboxScope, backend: str) -> None:
        await self.session.execute(
            update(AgentRun)
            .where(
                AgentRun.id == scope.owner_id,
                AgentRun.turn_id == scope.turn_id,
                AgentRun.uid == scope.uid,
                AgentRun.sandbox_backend == backend,
            )
            .values(sandbox_backend=None)
        )

    async def releasable(
        self, backend: str, idle_seconds: int, *, owner_id: str | None = None, discovered: set[str] | None = None,
    ) -> list[SandboxScope]:
        """只看没有后继 resume 的主 Run。子 Agent 独立拥有自己的环境。"""
        owner = aliased(AgentRun)
        successor = aliased(AgentRun)
        cutoff = datetime.now(UTC) - timedelta(seconds=idle_seconds)
        pending = owner.sandbox_backend == backend
        if discovered:
            # 兼容升级前的 Docker 容器及创建回执丢失后迟到的实例。
            pending = or_(pending, owner.id.in_(discovered) & owner.sandbox_backend.is_(None))
        query = (
            select(owner.turn_id, owner.id, owner.uid)
            .select_from(owner)
            .join(AgentRun, (AgentRun.turn_id == owner.turn_id) & (AgentRun.uid == owner.uid))
            .where(
                pending,
                owner.id == case((AgentRun.run_type == "subagent", AgentRun.id), else_=AgentRun.turn_id),
                or_(
                    AgentRun.agent_status.in_(("cancel_requested", "cancelled", "completed", "failed")),
                    (AgentRun.agent_status == "interrupted")
                    & ((AgentRun.run_type == "subagent") | (AgentRun.finished_at <= cutoff))
                    & ~select(successor.id).where(
                        successor.created_by_run_id == AgentRun.id,
                        successor.turn_id == AgentRun.turn_id,
                        successor.run_type == "resume",
                    ).exists(),
                ),
            )
        )
        if owner_id is not None:
            query = query.where(owner.id == owner_id)
        return [SandboxScope(*row) for row in (await self.session.execute(query)).all()]

    async def status(self, turn_id: str, uid: str) -> dict:
        """一次读取所有成员，避免把 Agent 终态当成整个 Turn 已清理。"""
        rows = (await self.session.execute(
            select(AgentRun.id, AgentRun.run_type, AgentRun.created_by_run_id, AgentRun.agent_status, AgentRun.sandbox_backend)
            .where(AgentRun.turn_id == turn_id, AgentRun.uid == uid)
        )).all()
        resumed = {r.created_by_run_id for r in rows if r.run_type == "resume"}
        main = next((r for r in rows if r.run_type != "subagent" and r.id not in resumed), None)
        if main is None:
            raise LookupError("Turn 不存在")
        status = main.agent_status
        pending = any(r.sandbox_backend for r in rows)
        active_child = any(
            r.run_type == "subagent" and r.agent_status in {"pending", "queued", "running", "cancel_requested"} for r in rows
        )
        if status == "cancelled" and (pending or active_child):
            status = "cancel_requested"
        return {
            "turn_id": turn_id,
            "run_id": main.id,
            "status": status,
            "sandbox_pending": pending,
            "active_child": active_child,
        }
