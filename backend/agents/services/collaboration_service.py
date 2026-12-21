"""以会话和发起 Run 为授权范围，每次工具调用使用独立事务。"""

from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.repositories import (
    AgentRepository,
    AgentRunRepository,
    AgentSessionRepository,
    AgentTurnRepository,
)
from backend.agents.repositories.agent_turn_repository import TURN_TERMINAL
from backend.agents.services.request_queue_service import enqueue_committed_run
from backend.agents.services.run_service import request_cancel_agent_run
from backend.agents.services.turn_service import TurnService
from backend.database.models import AgentRun, AgentTurn, Message
from backend.database.session import session_context
from backend.model import get_enabled_model
from backend.sandbox.transport import run_owner


@dataclass(frozen=True, slots=True)
class CollaborationService:
    uid: str
    thread_id: str
    run_id: str

    async def _caller(self, db: AsyncSession) -> AgentRun:
        runs = AgentRunRepository(db)
        caller = await runs.lock_user_run(run_id=self.run_id, uid=self.uid, thread_id=self.thread_id)
        if caller is None or caller.agent_status != "running":
            raise ValueError("当前执行已停止或会话不可用")
        owner = run_owner.get()
        if owner and (await runs.check_run_stopped(self.run_id, worker_id=owner)).stopped:
            raise ValueError("当前执行已失去租约")
        return caller

    async def list_agents(self) -> list[dict]:
        async with session_context() as db:
            await self._caller(db)
            agents = await AgentRepository(db).list_agents()
            return [{"slug": a.slug, "name": a.name, "description": a.description} for a in agents]

    async def submit(
        self, *, tool_call_id: str, description: str, agent_slug: str | None = None, thread_id: str | None = None
    ) -> dict:
        """分化和追加任务共用模型绑定、输入、首 Run 及投递逻辑。"""
        if not tool_call_id or not description.strip() or bool(agent_slug) == bool(thread_id):
            raise ValueError("请提供任务描述，并指定一个 Agent 或已分化的会话")
        async with session_context() as db:
            caller = await self._caller(db)
            turns = AgentTurnRepository(db)
            sessions = AgentSessionRepository(db)
            runs = AgentRunRepository(db)
            # 重放同一 checkpoint 的 tool_call 不重复分化或投递。
            key = f"{self.uid}:{caller.turn_id or self.run_id}:{tool_call_id}"
            request_id = sha256(key.encode()).hexdigest()
            existing = await runs.get_run_by_request_id(request_id)
            if existing:
                if (
                    existing.uid != self.uid
                    or existing.run_type != "subagent"
                    or (agent_slug and existing.agent_id != agent_slug)
                    or (thread_id and existing.thread_id != thread_id)
                    or (existing.run_metadata or {}).get("tool_call_id") != tool_call_id
                ):
                    raise ValueError("工具调用标识冲突")
                original = await db.get(Message, existing.trigger_message_id)
                if original is None or original.content != description or original.agent_run_id != existing.id:
                    raise ValueError("工具调用标识冲突")
                return _receipt(existing)

            child = None
            if thread_id:
                child = await turns.get_child(caller, thread_id)
                if child is None:
                    raise ValueError("目标会话不存在或不属于当前会话")
                if (
                    await turns.open_for_session(child.id)
                    or await runs.get_latest_active_for_thread(uid=self.uid, thread_id=thread_id)
                    or await runs.get_pending_interaction_run(uid=self.uid, thread_id=thread_id)
                ):
                    raise ValueError("目标会话尚有未结束的任务，请等待当前轮次结束")
                agent_slug = child.agent_id
            agent = await AgentRepository(db).get_by_slug_for_run_type(slug=agent_slug, run_type="subagent")
            if agent is None:
                raise ValueError("协作 Agent 不存在或已停用")
            bound_model = (child.agent_session_metadata or {}).get("model_spec") if child else None
            selected = (
                bound_model
                or (agent.agent_config or {}).get("model_spec")
                or (caller.run_metadata or {}).get("model_spec")
            )
            model = (await get_enabled_model(db, selected, category="chat")).model_ref
            if child is None:
                parent = await sessions.get_agent_session_by_id(caller.agent_session_id)
                if parent is None or parent.uid != self.uid or parent.deleted_at is not None:
                    raise ValueError("发起会话已不可用")
                child = await sessions.create_agent_session(
                    uid=self.uid,
                    thread_id=str(uuid4()),
                    agent_slug=agent.slug,
                    project_id=parent.project_id,
                    agent_session_metadata={"model_spec": model},
                )
                await sessions.create_session_relation(
                    uid=self.uid,
                    parent_agent_session=parent,
                    child_agent_session=child,
                    created_by_run_id=self.run_id,
                )
            message = await sessions.create_agent_input_message(
                agent_session_id=child.id,
                content=description,
                image_content=None,
                message_type="text",
                request_id=request_id,
            )
            run = await TurnService(db).start_turn(
                child,
                agent_slug=agent.slug,
                request_id=request_id,
                trigger_message_id=message.id,
                created_by_run_id=self.run_id,
                run_metadata={"model_spec": model, "tool_call_id": tool_call_id},
            )
            message.agent_run_id = run.id
            await db.commit()
            return _receipt(await enqueue_committed_run(db, run))

    async def inspect_turns(self, turn_ids: list[str]) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            turns = AgentTurnRepository(db)
            results = []
            for turn_id in dict.fromkeys(turn_ids):
                turn, run = await _target(turns, caller, turn_id)
                item = {**_receipt(run), "status": turn.status, "terminal": turn.status in TURN_TERMINAL}
                if turn.status == "completed":
                    message = await AgentSessionRepository(db).get_run_result_message(run.id)
                    item["result"] = message.content if message else None
                if turn.status == "waiting":
                    item["interrupt"] = (run.run_metadata or {}).get("interrupt")
                if turn.status == "failed":
                    item["error"] = run.error
                results.append(item)
            return results

    async def cancel_turn(self, turn_id: str) -> dict:
        async with session_context() as db:
            caller = await self._caller(db)
            turns = AgentTurnRepository(db)
            turn, run = await _target(turns, caller, turn_id)
            if turn.status not in TURN_TERMINAL:
                # 与恢复和 send_task 共用目标会话锁，再读取最新一次 Run。
                if not await turns.get_child(caller, run.thread_id):
                    raise ValueError("目标会话不可用")
                turn, run = await _target(turns, caller, turn_id)
                if turn.status not in TURN_TERMINAL:
                    await request_cancel_agent_run(run_id=run.id, current_uid=self.uid, db=db, allow_subagent=True)
        return (await self.inspect_turns([turn_id]))[0]


async def _target(turns: AgentTurnRepository, caller: AgentRun, turn_id: str) -> tuple[AgentTurn, AgentRun]:
    target = await turns.delegated_turn(caller, turn_id)
    if target is None:
        raise ValueError("任务不存在或不属于当前会话")
    return target


def _receipt(run: AgentRun) -> dict:
    return {
        "turn_id": run.turn_id,
        "thread_id": run.thread_id,
        "run_id": run.id,
        "agent_slug": run.agent_id,
        "status": run.agent_status,
    }
