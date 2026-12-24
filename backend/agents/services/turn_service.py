"""轮次的人工恢复、取消及用户可见的结果。"""

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import AgentMessageRepository, AgentRunRepository, AgentSessionRepository, AgentTurnRepository
from backend.agents.services.public_items import list_session_items, serialize_messages
from backend.agents.services.public_resources import public_run, turn_core
from backend.agents.services.run_creation import create_resume_run
from backend.agents.services.runtime_cleanup import has_pending_cleanup
from backend.agents.services.thread_access import require_thread
from backend.database.models import AgentRun, AgentSession, AgentTurn, Message
from backend.exception import AgentRunConflictError


def _summarize_turn_usage(audits: list[Message]) -> dict:
    """只累计已完成操作的可靠用量，显式报告缺失。"""
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    counted = 0
    for audit in audits:
        usage = audit.usage if isinstance(audit.usage, dict) else {}
        if not audit.operation_id or audit.execution_status != "completed":
            continue
        if any(type(usage.get(key)) is not int or usage[key] < 0 for key in totals):
            continue
        for key in totals:
            totals[key] += usage[key]
        counted += 1
    return {
        "available": counted > 0, "complete": bool(audits) and counted == len(audits),
        "operations": counted, "missing_operations": len(audits) - counted, **totals,
    }


class TurnService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.turns = AgentTurnRepository(db)
        self.runs = AgentRunRepository(db)
        self.sessions = AgentSessionRepository(db)

    async def _require_turn(self, uid: str, thread_id: str, turn_id: str) -> tuple[AgentSession, AgentTurn]:
        session = await require_thread(self.sessions, uid, thread_id)
        turn = await self.turns.get_for_scope(session, turn_id)
        if turn is None:
            raise LookupError("轮次不存在")
        return session, turn

    async def list_turn_page(self, *, uid: str, thread_id: str, after: str | None, limit: int, order: str) -> dict:
        """分页读取摘要，不加载整轮消息。"""
        session = await require_thread(self.sessions, uid, thread_id)
        rows = await self.turns.list_page(session, after=after, limit=limit, order=order)
        data = [turn_core(*row) for row in rows[:limit]]
        return {
            "data": data, "has_more": len(rows) > limit,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
        }

    async def list_turn_items(
        self, *, uid: str, thread_id: str, turn_id: str, message_limit: int, before_message_id: int | None,
    ) -> dict:
        """沿用会话历史的投影与显示顺序，仅返回本轮记录。"""
        session, turn = await self._require_turn(uid, thread_id, turn_id)
        return await list_session_items(
            self.db, session, message_limit=message_limit, before_message_id=before_message_id, turn_id=turn.id,
        )

    async def get_turn_snapshot(self, *, uid: str, thread_id: str, turn_id: str) -> dict:
        """只承认显式结果指针，允许迁移前已结束的轮次没有结果。"""
        session, turn = await self._require_turn(uid, thread_id, turn_id)
        runs = await self.turns.list_runs(session, turn)
        current = next((run for run in runs if run.id == turn.current_run_id), None)
        if turn.current_run_id and current is None:
            raise AgentRunConflictError("当前执行不属于该轮次")
        output = None
        if turn.result_run_id is not None:
            if (
                turn.status != "completed" or current is None or current.id != turn.result_run_id
                or current.agent_status != "completed" or current.output_message_id is None
            ):
                raise AgentRunConflictError("结果执行与轮次归属不一致")
            message = await AgentMessageRepository(self.db).get_run_result_message(current.id)
            if message is None or message.id != current.output_message_id:
                raise AgentRunConflictError("结果消息与执行段归属不一致")
            output, = await serialize_messages(self.db, session, [message], public=True)
        started = min((run.started_at for run in runs if run.started_at), default=None)
        return {
            **turn_core(turn, current, started),
            "thread_id": thread_id,
            "runs": [public_run(run) for run in runs],
            "output": output,
            "usage": _summarize_turn_usage(await self.turns.list_model_usage_audits(turn)),
            "error": {"type": current.error_type, "message": "执行失败"} if turn.status == "failed" and current else None,
        }

    async def lock_control_target(
        self, *, uid: str, thread_id: str, turn_id: str, expected_run_id: str, waitpoint_id: str | None = None,
        root_thread_id: str | None = None,
    ) -> AgentRun:
        """与结算保持相同的会话、执行段、轮次锁序，拒绝过期页面上的操作。"""
        if root_thread_id is None:
            session, _ = await self._require_turn(uid, thread_id, turn_id)
        else:
            root = await require_thread(self.sessions, uid, root_thread_id)
            members = await self.sessions.list_tree_for_user(root_agent_session_id=root.id, uid=uid)
            session = next((item for item in members if item.thread_id == thread_id and item.id != root.id), None)
            if session is None:
                raise LookupError("协作会话不存在")
        locked = await self.sessions.get_agent_session_by_thread_id_for_user(
            thread_id=thread_id, user_id=uid, for_update=True,
        )
        if locked is None or locked.id != session.id:
            raise LookupError("会话不存在")
        run = await self.runs.lock_user_run(run_id=expected_run_id, uid=uid, thread_id=thread_id)
        if run is None or run.agent_session_id != locked.id or run.turn_id != turn_id:
            raise AgentRunConflictError("执行段不属于目标轮次")
        turn = await self.turns.lock_turn(turn_id)
        if turn is None or turn.agent_session_id != locked.id:
            raise LookupError("轮次不存在")
        if waitpoint_id is None:
            if turn.current_run_id != run.id or turn.status not in {"running", "waiting", "cancel_requested", "cancelled"}:
                raise AgentRunConflictError("轮次已结束或执行段已变化")
        elif turn.current_run_id == run.id:
            if (turn.waitpoint or {}).get("id") != waitpoint_id:
                raise AgentRunConflictError("等待点已变化")
        else:
            # 恢复成功后等待点已清除。重放还要由 resume_turn 复核请求标识与回答。
            child = await self.runs.get_resume_child(run.id)
            if child is None or child.turn_id != turn.id or (child.run_metadata or {}).get("waitpoint_id") != waitpoint_id:
                raise AgentRunConflictError("等待点已经变化或已消费")
        return run

    async def cancel_run(
        self, *, run_id: str, current_uid: str, allow_subagent: bool = False,
    ) -> tuple[AgentRun, list[str]]:
        """仅取消目标轮次，信号留待提交后发布。"""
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

        if await has_pending_cleanup(self.db, thread_id):
            raise AgentRunConflictError("仍在清理上一执行段，请稍后重试")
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
            turn.current_run_id = parent.id
        resume = await create_resume_run(
            self.runs, self.turns, turn, agent_session, parent, request_id=request_id, metadata=run_metadata,
        )
        return resume, True
