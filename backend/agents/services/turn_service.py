"""Turn 生命周期。请求与恢复由入口持有会话锁，checkpoint 结算独立持锁并提交。"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import (
    AgentRunRepository,
    AgentRunRequestQueueRepository,
    AgentSessionRepository,
    AgentTurnRepository,
)
from backend.database.models import AgentRun, AgentRunRequest, AgentSession, AgentTurn, Message
from backend.exception import AgentRunConflictError
from backend.model import get_enabled_model


@dataclass(frozen=True)
class TurnSettlement:
    """已提交的裁决。Worker 只负责交付后继、通知和事件。"""

    run_id: str
    status: str
    turn_id: str | None
    next_run_id: str | None
    signal_run_ids: tuple[str, ...]


class TurnService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.turns = AgentTurnRepository(db)
        self.runs = AgentRunRepository(db)
        self.sessions = AgentSessionRepository(db)
        self.queue = AgentRunRequestQueueRepository(db)

    async def _create_run(
        self,
        turn: AgentTurn,
        session: AgentSession,
        *,
        agent_slug: str,
        request_id: str,
        trigger_message_id: int | None,
        run_metadata: dict,
        run_type: str,
        run_id: str | None = None,
        created_by_run_id: str | None = None,
    ) -> AgentRun:
        if turn.agent_session_id != session.id or turn.finished_at is not None:
            raise AgentRunConflictError("执行段必须属于本会话未结束的轮次")
        run = await self.runs.create_run(
            turn_id=str(turn.id), run_id=run_id or str(uuid4()),
            thread_id=str(session.thread_id), agent_session_id=int(session.id), uid=str(session.uid),
            agent_slug=agent_slug, request_id=request_id, trigger_message_id=trigger_message_id,
            run_type=run_type, created_by_run_id=created_by_run_id, run_metadata=run_metadata,
        )
        turn.current_run_id = run.id
        turn.waitpoint = None
        turn.status = "running"
        await self.db.flush()
        return run

    async def start_turn(
        self,
        agent_session: AgentSession,
        *,
        agent_slug: str,
        request_id: str,
        trigger_message_id: int,
        run_metadata: dict,
        run_id: str | None = None,
        created_by_run_id: str | None = None,
    ) -> AgentRun:
        turn = await self.turns.create_turn(int(agent_session.id))
        return await self._create_run(
            turn, agent_session, run_id=run_id,
            agent_slug=agent_slug,
            request_id=request_id,
            trigger_message_id=trigger_message_id,
            run_type="subagent" if created_by_run_id else "chat",
            created_by_run_id=created_by_run_id,
            run_metadata=run_metadata,
        )

    async def dispatch_request(
        self, agent_session: AgentSession, request: AgentRunRequest, *,
        run_metadata: dict, run_id: str | None = None, continuing: AgentTurn | None = None,
    ) -> AgentRun:
        """首次派发和安全点接续共享同一套输入绑定及请求回执逻辑。"""
        if request.uid != agent_session.uid or request.thread_id != agent_session.thread_id:
            raise AgentRunConflictError("请求不属于当前会话")
        if continuing is None:
            turn = await self.turns.create_turn(int(agent_session.id))
        else:
            turn = continuing
            if turn.status != "running" or request.dispatch_policy != "steer" or request.status != "queued":
                raise AgentRunConflictError("转向请求不属于正在执行的轮次")
            run_metadata = {**run_metadata, "previous_run_id": turn.current_run_id}
        run = await self._create_run(
            turn, agent_session, run_id=run_id,
            agent_slug=str(request.agent_id), request_id=str(request.request_id),
            trigger_message_id=int(request.trigger_message_id), run_type="chat", run_metadata=run_metadata,
        )
        if request.status == "queued":
            await self.sessions.promote_queued_input_message(int(request.trigger_message_id), str(run.id))
        else:
            await self.sessions.bind_input_message_to_run(run)
        now = datetime.now(UTC)
        await self.queue.mark_dispatched(str(request.request_id), run_id=str(run.id), now=now)
        request.status = "dispatched"
        request.dispatched_run_id = str(run.id)
        request.dispatched_at = request.updated_at = now
        return run

    async def cancel_run(
        self, *, run_id: str, current_uid: str, allow_subagent: bool = False,
    ) -> tuple[AgentRun, list[str]]:
        """在同一事务内处理取消及委派链，信号留待提交后发布。"""
        signal_run_ids: list[str] = []
        run = await self.runs.get_user_run(
            run_id=run_id,
            uid=current_uid,
        )
        if run is None:
            raise ValueError(f"Agent Run 不存在或不属于当前用户：{run_id}")
        if not allow_subagent and str(getattr(run, "run_type", "chat")) == "subagent":
            raise AgentRunConflictError("子智能体运行不支持直接取消，请取消父智能体运行")

        run = await self.runs.request_cancel(run_id)
        if run is None:
            raise ValueError(f"Agent Run 不存在：{run_id}")
        if str(run.agent_status) in {"cancel_requested", "cancelled"}:
            _, signal_run_ids = await self.runs.cascade_cancel_descendants([run_id])
        if str(run.agent_status) == "cancel_requested":
            signal_run_ids.append(run_id)

        return run, signal_run_ids

    @staticmethod
    def _validate_answers(parent: AgentRun, answers: dict) -> None:
        interrupt_payload = dict(parent.run_metadata or {}).get("interrupt")
        questions = (
            interrupt_payload.get("questions")
            if isinstance(interrupt_payload, dict)
            else None
        )
        if not isinstance(questions, list) or not questions:
            raise ValueError("父 Run 缺少有效 questions")
        question_ids: set[str] = set()
        for question in questions:
            if not isinstance(question, dict):
                raise ValueError("父 Run 的问题结构无效")
            question_id = question.get("question_id")
            options = question.get("options")
            if (
                not isinstance(question_id, str) or not question_id
                or question_id in question_ids
                or not isinstance(question.get("question"), str)
                or not question["question"].strip()
                or not isinstance(options, list) or not options
                or not all(
                    isinstance(option, dict)
                    and isinstance(option.get("label"), str) and option["label"].strip()
                    and isinstance(option.get("value"), str) and option["value"]
                    for option in options
                )
            ):
                raise ValueError("父 Run 的问题或选项结构无效")
            question_ids.add(question_id)
            if answers.get(question_id) not in [option["value"] for option in options]:
                raise ValueError("回答不在父 Run 对应问题的选项中")
        if set(answers) != question_ids:
            raise ValueError("回答必须覆盖父 Run 的全部问题，且不能包含多余问题")

    async def resume_turn(
        self, *, uid: str, thread_id: str, agent_id: str,
        interrupted_run_id: str, request_id: str, run_metadata: dict,
    ) -> tuple[AgentRun, bool]:
        """持锁校验中断、消费等待点。重复回答返回原 Run，不再投递。"""
        owned_parent = await self.runs.get_user_run(
            run_id=interrupted_run_id,
            uid=uid,
        )
        if owned_parent is None:
            raise LookupError("被打断的 Agent Run 不存在或不属于当前用户")
        if str(owned_parent.thread_id) != thread_id:
            raise AgentRunConflictError("恢复请求与父 Run 的会话不匹配")
        if str(owned_parent.agent_id) != agent_id:
            raise AgentRunConflictError("恢复请求与父 Run 的智能体不匹配")

        agent_session = await self.sessions.get_agent_session_by_thread_id_for_user(
            thread_id=thread_id,
            user_id=uid,
            for_update=True,
        )
        if agent_session is None:
            raise LookupError("当前会话不存在或已删除")

        parent = await self.runs.lock_user_run(
            run_id=interrupted_run_id,
            uid=uid,
            thread_id=thread_id,
        )
        if parent is None or parent.agent_session_id != agent_session.id or parent.agent_id != agent_id:
            raise AgentRunConflictError("父 Run 当前不可恢复")
        if str(parent.agent_status) != "interrupted":
            raise AgentRunConflictError("父 Run 不处于 interrupted 状态")

        answers = run_metadata["resume"]["answers"]
        self._validate_answers(parent, answers)
        existing = await self.runs.get_resume_child(interrupted_run_id)
        if existing is not None:
            if str(existing.request_id) == request_id:
                if dict(existing.run_metadata or {}).get("resume", {}).get("answers") != answers:
                    raise AgentRunConflictError("相同 request_id 不能提交不同回答")
                return existing, False
            raise AgentRunConflictError("当前问题已经回答")

        if (
            await self.runs.get_latest_active_for_thread(
                uid=uid,
                thread_id=thread_id,
            )
            is not None
        ):
            raise AgentRunConflictError("当前会话有正在执行的任务")

        # 模型配置由父 Run 决定，回答请求不能替换模型。
        parent_metadata = dict(parent.run_metadata or {})
        parent_model_spec = parent_metadata.get("model_spec")
        if not isinstance(parent_model_spec, str) or not parent_model_spec:
            raise ValueError("父 Run 缺少模型配置")
        run_metadata = {**run_metadata, "model_spec": parent_model_spec}

        if getattr(parent, "turn_id", None):
            turn = await self.turns.lock_turn(str(parent.turn_id))
            if turn is None or turn.agent_session_id != parent.agent_session_id or turn.status != "waiting":
                raise AgentRunConflictError("当前轮次不可恢复")
            point = turn.waitpoint or {}
            if turn.current_run_id != parent.id or point.get("run_id") != parent.id or point.get("kind") != "human":
                raise AgentRunConflictError("等待点已经变化或已消费")
            if point.get("id"):
                run_metadata = {**run_metadata, "waitpoint_id": point["id"]}
        else:
            # 老数据首次人工恢复时，在同一事务补齐被中断 Run 的轮次。
            turn = await self.turns.create_turn(int(parent.agent_session_id))
            parent.turn_id = turn.id
        resume = await self._create_run(
            turn, agent_session,
            agent_slug=str(parent.agent_id),
            request_id=request_id,
            trigger_message_id=None,
            run_type="resume",
            created_by_run_id=str(parent.id),
            run_metadata=run_metadata,
        )
        return resume, True

    async def _pending_steer(self, run: AgentRun) -> AgentRunRequest | None:
        if run.agent_status != "running" or run.run_type != "chat":
            return None
        head = await self.queue.pop_next_queued_for_thread(run.thread_id)
        if head is None or head.dispatch_policy != "steer":
            return None
        if head.uid != run.uid or head.agent_id != run.agent_id:
            raise AgentRunConflictError("转向请求与当前执行段归属不一致")
        try:
            await get_enabled_model(self.db, (head.agent_request_config or {}).get("model_spec"), category="chat")
        except (LookupError, ValueError) as exc:
            # 未产生输出时不可伪造完成。事务回滚后仍可显式重试该输入。
            await self.queue.mark_failed(head.request_id, error=str(exc))
            return None
        return head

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

            steer = await self._pending_steer(run) if interrupt is None else None

            output = await persist_messages()
            if output is not None:
                if str(output.agent_run_id) != run_id or output.agent_session_id != session.id:
                    raise AgentRunConflictError("输出消息不属于当前执行段")
                await self.runs.set_output_message(run_id=run_id, output_message_id=int(output.id), worker_id=worker_id)
            if run.agent_status == "cancel_requested":
                status = "cancelled"
            elif interrupt is not None:
                status = "interrupted"
            elif steer is not None:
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
                if steer is None:
                    raise AgentRunConflictError("缺少接续请求")
                if turn is None:
                    # 兼容迁移前已在执行、尚未分组的 chat Run。
                    turn = await self.turns.create_turn(int(session.id))
                    run.turn_id = turn.id
                    turn.current_run_id = run.id
                successor = await self.dispatch_request(
                    session, steer, continuing=turn,
                    run_metadata={**(steer.agent_request_config or {}), "request_id": str(steer.request_id)},
                )
                next_run_id = str(successor.id)
                run.run_metadata = {**(run.run_metadata or {}), "next_run_id": next_run_id}
            receipt = TurnSettlement(
                run_id, status, run.turn_id, next_run_id, tuple(terminal.cascaded_signal_run_ids),
            )
            await self.db.commit()
            return receipt
        except BaseException:
            await self.db.rollback()
            raise
