"""在同一事务内结算 checkpoint、执行租约、轮次状态和转向后继。"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentInput, AgentRun, Attachment, Message
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.execution.queue_control import is_steerable_run
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.repositories import (
    AgentInputQueueRepository,
    AgentInputRepository,
    AgentRunRepository,
    AgentSessionRepository,
    AgentTurnRepository,
)
from backend.services.model_service import get_enabled_model


@dataclass(frozen=True)
class TurnSettlement:
    """已提交的裁决。Worker 只负责交付后继、通知和事件。"""

    run_id: str
    status: str
    turn_id: str | None
    next_run_id: str | None


class RunLifecycle:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.turns = AgentTurnRepository(db)
        self.runs = AgentRunRepository(db)
        self.sessions = AgentSessionRepository(db)
        self.queue = AgentInputQueueRepository(db)

    async def _pending_steer(self, run: AgentRun) -> tuple[AgentInput, list[Attachment]] | None:
        if not is_steerable_run(run):
            return None
        head = await self.queue.pop_next_queued_for_thread(run.thread_id)
        if head is None or head.dispatch_policy != "steer":
            return None
        if head.uid != run.uid or head.agent_id != run.agent_id:
            raise AgentRunConflictError("转向请求与当前执行段归属不一致")
        # 排队后提升为转向的输入也必须沿用当前段的模型。
        model_spec = (run.run_metadata or {}).get("model_spec") if run.turn_id else None
        config = dict(head.agent_request_config or {})
        if model_spec:
            config["model_spec"] = model_spec
        # 转向接续同一轮任务，不能通过提升排队输入改变已授权的策略。
        config.pop("tool_approval_mode", None)
        if "tool_approval_mode" in (run.run_metadata or {}):
            config["tool_approval_mode"] = run.run_metadata["tool_approval_mode"]
        head.agent_request_config = config
        try:
            await get_enabled_model(self.db, (head.agent_request_config or {}).get("model_spec"), category="chat")
            attachments = await AgentInputRepository(self.db).load_attachments(head)
        except (LookupError, ValueError) as exc:
            # 未产生输出时不可伪造完成。事务回滚后仍可显式重试该输入。
            await self.queue.mark_failed(head.request_id, error=str(exc))
            return None
        return head, attachments

    async def settle_checkpoint(
        self, *, thread_id: str, uid: str, run_id: str, worker_id: str,
        persist_messages: Callable[[], Awaitable[Message | None]],
        interrupt: dict | None = None,
    ) -> TurnSettlement:
        """与提交请求、人工恢复串行。任何一步失败都撤销本次输出和执行段切换。"""
        try:
            session = await self.sessions.get_agent_session_by_thread_id_for_user(
                thread_id=thread_id, user_id=uid, for_update=True,
            )
            run = await self.runs.lock_for_output_update(run_id, worker_id=worker_id)
            if session is None or run.agent_session_id != session.id or run.uid != uid or run.thread_id != thread_id:
                raise AgentRunConflictError("执行段与会话归属不一致")
            turn = await self.turns.lock_turn(run.turn_id) if run.turn_id else None
            if run.turn_id and (
                turn is None or turn.current_run_id != run.id or turn.agent_session_id != session.id
                or turn.status not in {"running", "cancel_requested"}
            ):
                raise AgentRunConflictError("执行段已失效，不能提交本轮结果")

            pending = await self._pending_steer(run) if interrupt is None else None

            output = await persist_messages()
            if output is not None:
                if str(output.agent_run_id) != run_id or output.agent_session_id != session.id:
                    raise AgentRunConflictError("输出消息不属于当前执行段")
                await self.runs.set_output_message(run_id=run_id, output_message_id=int(output.id), worker_id=worker_id)
            if run.agent_status == "cancel_requested":
                status = "cancelled"
            elif interrupt is not None:
                status = "interrupted"
            elif pending is not None:
                status = "yielded"
            elif output is not None:
                status = "completed"
            else:
                raise ValueError("最终 checkpoint 缺少当前 Run 的回答")

            terminal = await self.runs.set_agent_terminal(
                run_id, worker_id=worker_id, status=status,
                error=json.dumps(interrupt, ensure_ascii=False) if interrupt is not None else None,
                error_type=str(interrupt.get("name") or "interrupted") if interrupt is not None else None,
            )
            if terminal.run is None or not terminal.changed:
                raise AgentRunConflictError("执行归属或租约失效，终态未写入")
            status = str(terminal.run.agent_status)
            next_run_id = None
            if status == "yielded":
                if pending is None:
                    raise AgentRunConflictError("缺少接续请求")
                steer, attachments = pending
                if turn is None:
                    # 兼容迁移前已在执行、尚未分组的 chat Run。
                    turn = await self.turns.create_turn(int(session.id))
                    run.turn_id = turn.id
                    await self.turns.set_current(turn, run)
                successor = await RunCreation(self.db).dispatch_request(
                    session, steer, continuing=turn, attachments=attachments,
                    run_metadata={**(steer.agent_request_config or {}), "request_id": str(steer.request_id)},
                )
                next_run_id = str(successor.id)
                run.run_metadata = {**(run.run_metadata or {}), "next_run_id": next_run_id}
            receipt = TurnSettlement(
                run_id, status, run.turn_id, next_run_id,
            )
            await self.db.commit()
            return receipt
        except BaseException:
            await self.db.rollback()
            raise
