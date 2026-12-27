"""一轮任务的持久化及会话范围查询。"""

from datetime import UTC, datetime

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import MODEL_AUDIT_MESSAGE_TYPE, AgentRun, AgentRunRequest, AgentSession, AgentSessionRelation, AgentTurn, Message
from backend.services.agent_service.repositories.cooperation_events import CooperationEventRepository

TURN_TERMINAL = frozenset({"completed", "cancelled", "failed"})


def get_turn_wait(run: AgentRun) -> dict | None:
    """只有由 Worker 挂起的 Run 才包含检查点等待条件。"""
    wait = (getattr(run, "run_metadata", None) or {}).get("turn_wait")
    return wait if isinstance(wait, dict) else None


class AgentTurnRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create_turn(self, agent_session_id: int) -> AgentTurn:
        turn = AgentTurn(agent_session_id=agent_session_id, status="running")
        self.session.add(turn)
        await self.session.flush()
        return turn

    async def set_current(self, turn: AgentTurn, run: AgentRun) -> None:
        """执行段必须属于本会话的开放轮次，接续后消费原等待点。"""
        if run.turn_id != turn.id or run.agent_session_id != turn.agent_session_id:
            raise ValueError("当前 Run 不属于目标 Turn")
        if turn.status not in {"running", "waiting"} or turn.finished_at is not None:
            raise ValueError("Turn 当前状态不能接续执行")
        turn.current_run_id = run.id
        turn.waitpoint = None
        turn.status = "running"
        await self.session.flush()

    async def open_for_session(self, session_id: int) -> AgentTurn | None:
        result = await self.session.execute(
            select(AgentTurn).where(AgentTurn.agent_session_id == session_id, AgentTurn.finished_at.is_(None))
        )
        return result.scalar_one_or_none()

    async def get_for_scope(self, session: AgentSession, turn_id: str) -> AgentTurn | None:
        """只在已授权会话内查找轮次，列表游标也使用同一约束。"""
        return await self.session.scalar(select(AgentTurn).where(
            AgentTurn.id == turn_id, AgentTurn.agent_session_id == session.id,
        ))

    @staticmethod
    def _views(uid: str):
        """执行段由指针确定，恢复与转向不重置整轮开始时间。"""
        segment = aliased(AgentRun)
        started = (
            select(func.min(segment.started_at))
            .where(segment.turn_id == AgentTurn.id, segment.agent_session_id == AgentTurn.agent_session_id, segment.uid == uid)
            .correlate(AgentTurn).scalar_subquery()
        )
        return (
            select(AgentTurn, AgentRun, started)
            .outerjoin(AgentRun, and_(
                AgentRun.id == AgentTurn.current_run_id,
                AgentRun.turn_id == AgentTurn.id,
                AgentRun.agent_session_id == AgentTurn.agent_session_id,
                AgentRun.uid == uid,
            ))
            .execution_options(populate_existing=True)
        )

    async def list_current_views(self, *, session_ids: list[int], uid: str) -> dict:
        """一次读取这一页会话的开放轮次或最近结束的轮次。"""
        if not session_ids:
            return {}
        ranked = (
            select(AgentTurn.id, func.row_number().over(
                partition_by=AgentTurn.agent_session_id,
                order_by=(AgentTurn.finished_at.is_(None).desc(), AgentTurn.created_at.desc(), AgentTurn.id.desc()),
            ).label("position"))
            .where(AgentTurn.agent_session_id.in_(session_ids))
            .subquery()
        )
        rows = await self.session.execute(
            self._views(uid).join(ranked, ranked.c.id == AgentTurn.id).where(ranked.c.position == 1)
        )
        return {turn.agent_session_id: (turn, run, started) for turn, run, started in rows.all()}

    async def list_page(self, session: AgentSession, *, after: str | None, limit: int, order: str) -> list:
        """按创建时间和 ID 稳定翻页，多取一行判断是否还有下一页。"""
        query = self._views(session.uid).where(AgentTurn.agent_session_id == session.id)
        created, key = AgentTurn.created_at, AgentTurn.id
        descending = order == "desc"
        if after is not None:
            anchor = await self.get_for_scope(session, after)
            if anchor is None:
                raise ValueError("after 不属于当前会话")
            time_after = created < anchor.created_at if descending else created > anchor.created_at
            id_after = key < anchor.id if descending else key > anchor.id
            query = query.where(or_(time_after, and_(created == anchor.created_at, id_after)))
        ordering = (created.desc(), key.desc()) if descending else (created, key)
        return list((await self.session.execute(query.order_by(*ordering).limit(limit + 1))).all())

    async def list_runs(self, session: AgentSession, turn: AgentTurn) -> list[AgentRun]:
        """只读取显式绑定的执行段，不借用相邻轮次。"""
        rows = await self.session.execute(
            select(AgentRun).where(
                AgentRun.agent_session_id == session.id, AgentRun.thread_id == session.thread_id,
                AgentRun.uid == session.uid, AgentRun.turn_id == turn.id,
            ).order_by(AgentRun.created_at, AgentRun.id)
        )
        return list(rows.scalars())

    @staticmethod
    def _latest_model_ids(agent_session_id: int):
        """按执行段和模型操作去重。缺少操作标识的审计行各自计为缺失。"""
        return (
            select(func.max(Message.id))
            .join(AgentRun, AgentRun.id == Message.agent_run_id)
            .where(
                AgentRun.agent_session_id == agent_session_id,
                Message.agent_session_id == agent_session_id, Message.role.in_(("ai", "assistant")),
                # checkpoint 会将中间调用也转为 text，只有最后一个是结果指针。
                or_(
                    Message.message_type == MODEL_AUDIT_MESSAGE_TYPE,
                    and_(
                        Message.operation_id.is_not(None),
                        or_(Message.message_type == "text", AgentRun.output_message_id == Message.id),
                    ),
                ),
            )
            .group_by(
                Message.agent_run_id, Message.operation_id,
                case((or_(Message.operation_id.is_(None), Message.operation_id == ""), Message.id)),
            )
        )

    async def list_model_operation_ids(self, *, agent_session_id: int, run_ids: list[str]) -> set[int]:
        """整段取最新操作，避免分页时把旧记录再次计入。"""
        if not run_ids:
            return set()
        query = self._latest_model_ids(agent_session_id).where(AgentRun.id.in_(run_ids))
        return set((await self.session.execute(query)).scalars())

    async def list_model_usage_audits(self, turn: AgentTurn) -> list[Message]:
        """轮次汇总和逐条消息使用相同的模型操作集合。"""
        ids = self._latest_model_ids(turn.agent_session_id).where(AgentRun.turn_id == turn.id)
        rows = await self.session.execute(select(Message).where(Message.id.in_(ids)).order_by(Message.id.desc()))
        return list(rows.scalars())

    async def lock_turn(self, turn_id: str) -> AgentTurn | None:
        result = await self.session.execute(
            select(AgentTurn)
            .where(AgentTurn.id == turn_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def sync_run(self, run: AgentRun, *, cancellation_cleaned: bool = False) -> None:
        """调用方已锁定当前 Run。终态保持单向，旧版无轮次的 Run 沿用原逻辑。"""
        if not getattr(run, "turn_id", None):
            return
        turn = await self.lock_turn(str(run.turn_id))
        if turn is None or turn.finished_at is not None:
            return
        if turn.current_run_id is not None and turn.current_run_id != run.id:
            raise ValueError("非当前 Run 不能修改 Turn")
        turn.current_run_id = run.id
        status = str(run.agent_status)
        if status in {"cancelled", "failed"} and not cancellation_cleaned:
            # 恢复段在认领前就已消费数据库等待点，图中仍可能有上段未执行的工具。
            if turn.waitpoint or run.started_at is not None or run.run_type == "resume":
                run.checkpoint_cleanup_pending = True
        if status == "cancelled" and (run.checkpoint_cleanup_pending or run.runtime_cleanup_pending):
            # 保留开放轮次和等待点，完成外部清理后再终结并发布一次通知。
            turn.status = "cancel_requested"
            return
        if status == "interrupted":
            interrupt = (run.run_metadata or {}).get("interrupt") or {}
            turn.status = "waiting"
            if run.error_type == "cooperation_wait":
                turn.waitpoint = {"run_id": run.id, "kind": "cooperation", "id": run.id, "groups": interrupt["groups"]}
            else:
                turn.waitpoint = {"run_id": run.id, "kind": "human", "id": interrupt.get("interrupt_id")}
        elif status == "pending" and (wait := get_turn_wait(run)):
            turn.status = "waiting"
            turn.waitpoint = {"run_id": run.id, "kind": "cooperation", "id": wait["token"]}
        elif status in {"running", "cancel_requested"}:
            turn.status = status
            turn.waitpoint = None
        elif status in TURN_TERMINAL:
            turn.status = status
            turn.waitpoint = None
            turn.result_run_id = run.id if status == "completed" else None
            turn.finished_at = run.finished_at or datetime.now(UTC)
        if status in TURN_TERMINAL or (status == "interrupted" and run.error_type != "cooperation_wait"):
            await CooperationEventRepository(self.session).append(
                run, status="waiting_for_user" if status == "interrupted" else status,
            )

    async def get_child(self, caller: AgentRun, target: str, *, by_path: bool = False) -> AgentSession | None:
        key = AgentSession.cooperation_path if by_path else AgentSession.thread_id
        result = await self.session.execute(
            select(AgentSession)
            .join(AgentSessionRelation, AgentSessionRelation.child_agent_session_id == AgentSession.id)
            .where(
                key == target,
                AgentSession.uid == caller.uid,
                AgentSession.deleted_at.is_(None),
                AgentSessionRelation.uid == caller.uid,
                AgentSessionRelation.parent_agent_session_id == caller.agent_session_id,
                AgentSessionRelation.deleted_at.is_(None),
            )
            .with_for_update(of=AgentSession)
        )
        return result.scalar_one_or_none()

    async def delegated_turn(self, caller: AgentRun, turn_id: str) -> tuple[AgentTurn, AgentRun] | None:
        """按用户可访问的会话和精确轮次返回执行，禁止自等待与自取消。"""
        from backend.services.agent_service.repositories.agent_session_repository import AgentSessionRepository

        available = AgentSessionRepository.accessible_sessions(caller.uid).with_only_columns(AgentSession.id)
        result = await self.session.execute(
            select(AgentTurn, AgentRun)
            .select_from(AgentTurn)
            .join(AgentRun, AgentRun.turn_id == AgentTurn.id)
            .where(
                AgentTurn.id == turn_id,
                AgentTurn.agent_session_id.in_(available),
                AgentTurn.agent_session_id != caller.agent_session_id,
                AgentRun.agent_session_id == AgentTurn.agent_session_id,
                AgentRun.uid == caller.uid,
                AgentRun.id == func.coalesce(AgentTurn.result_run_id, AgentTurn.current_run_id),
            )
            .execution_options(populate_existing=True)
        )
        row = result.one_or_none()
        return (row[0], row[1]) if row else None

    async def cooperation_waiters(self, completed_turn_id: str | None = None) -> list[str]:
        """按实际等待目标唤醒发起方。定时扫描覆盖丢失的通知和超时。"""
        query = select(AgentTurn.id).where(
            AgentTurn.status == "waiting", AgentTurn.waitpoint["kind"].as_string() == "cooperation",
            AgentTurn.waitpoint["groups"].is_not(None),
        )
        if completed_turn_id is None:
            return list((await self.session.execute(query)).scalars())

        target = (await self.session.execute(
            select(AgentSession.uid, AgentSession.thread_id)
            .join(AgentTurn, AgentTurn.agent_session_id == AgentSession.id)
            .where(AgentTurn.id == completed_turn_id)
        )).one_or_none()
        if target is None:
            return []
        # 同一用户可委派给同级会话或另一棵树。只锁定并复核确实关注本次完成的等待点。
        waiting = (await self.session.execute(
            query.add_columns(AgentTurn.waitpoint)
            .join(AgentSession, AgentSession.id == AgentTurn.agent_session_id)
            .where(AgentSession.uid == target.uid, AgentSession.deleted_at.is_(None))
        )).all()
        if not waiting:
            return []
        # Input 可绑定到首个 Run，最终交付则可能来自同一 Turn 的恢复 Run。
        inputs = set((await self.session.execute(
            select(AgentRunRequest.request_id)
            .join(AgentRun, AgentRun.id == AgentRunRequest.dispatched_run_id)
            .where(
                AgentRun.turn_id == completed_turn_id, AgentRun.uid == target.uid,
                AgentRunRequest.uid == target.uid, AgentRunRequest.thread_id == target.thread_id,
            )
        )).scalars())
        return [
            turn_id for turn_id, point in waiting
            if any(
                completed_turn_id in group.get("turn_ids", ())
                or target.thread_id in group.get("thread_ids", ())
                or not inputs.isdisjoint(group.get("input_ids", ()))
                for group in point["groups"]
            )
        ]

    async def ready_responses(self, groups: list[dict], now: datetime) -> dict[str, bool]:
        """仅回答已就绪或已超时的中断，其他并行等待继续留在图中。"""
        turn_ids = {key for group in groups for key in group.get("turn_ids", [])}
        input_ids = {key for group in groups for key in group.get("input_ids", [])}
        states = {}
        if turn_ids:
            rows = await self.session.execute(select(AgentTurn.id, AgentTurn.status).where(AgentTurn.id.in_(turn_ids)))
            states = dict(rows.all())
        inputs = {}
        if input_ids:
            rows = await self.session.execute(
                select(AgentRunRequest.request_id, AgentRunRequest.status, AgentTurn.status)
                .outerjoin(AgentRun, AgentRun.id == AgentRunRequest.dispatched_run_id)
                .outerjoin(AgentTurn, AgentTurn.id == AgentRun.turn_id)
                .where(AgentRunRequest.request_id.in_(input_ids))
            )
            inputs = {key: status if status != "dispatched" else turn_status for key, status, turn_status in rows}
        responses = {}
        for group in groups:
            keys = group.get("turn_ids") or group.get("input_ids")
            source = states if group.get("turn_ids") else inputs
            predicate = all if group["mode"] == "all" else any
            complete = predicate(source.get(key) in TURN_TERMINAL | {"rejected", None} for key in keys)
            if complete or (group.get("deadline") and now >= datetime.fromisoformat(group["deadline"])):
                responses[group["id"]] = complete
        return responses

    async def wait_ready(self, wait: dict) -> bool:
        """一个检查点可能有多个并行等待调用，逐一满足后一次性恢复。"""
        groups = wait["groups"]
        ids = {turn_id for group in groups for turn_id in group["turn_ids"]}
        rows = await self.session.execute(select(AgentTurn.id, AgentTurn.status).where(AgentTurn.id.in_(ids)))
        states = dict(rows.all())
        for group in groups:
            ready = all if group["mode"] == "all" else any
            # 目标被删除时也要恢复，让工具重新校验访问权限，避免永久等待。
            if not ready(
                turn_id not in states or states[turn_id] in TURN_TERMINAL for turn_id in group["turn_ids"]
            ):
                return False
        return True

    async def parent_waiters(self, turn_id: str) -> list[AgentRun]:
        origin = aliased(AgentRun)
        creator = aliased(AgentRun)
        result = await self.session.execute(
            select(AgentRun)
            .join(creator, creator.agent_session_id == AgentRun.agent_session_id)
            .join(origin, origin.created_by_run_id == creator.id)
            .where(
                origin.turn_id == turn_id,
                origin.run_type == "subagent",
                AgentRun.agent_status == "pending",
                AgentRun.uid == origin.uid,
                AgentRun.worker_id.is_(None),
            )
        )
        return [run for run in result.scalars() if get_turn_wait(run)]
