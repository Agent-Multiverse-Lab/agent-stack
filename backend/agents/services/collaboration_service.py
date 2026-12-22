"""以会话和发起 Run 为授权范围，每次工具调用使用独立事务。"""

from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.receipts import intent_hash
from backend.agents.repositories import (
    AgentMessageRepository,
    AgentRepository,
    AgentRunRepository,
    AgentRunRequestQueueRepository,
    AgentRunRequestRepository,
    AgentSessionRepository,
    AgentTurnRepository,
)
from backend.agents.repositories.agent_turn_repository import TURN_TERMINAL
from backend.agents.services.cooperation_sessions import create_member, identity, session_tree
from backend.agents.services.run_service import request_cancel_agent_run
from backend.agents.services.scheduler import dispatch_head_in_transaction, enqueue_committed_run
from backend.database.models import AgentRun, AgentSession, AgentTurn, Message
from backend.database.session import session_context
from backend.model import get_enabled_model
from backend.sandbox.transport import run_owner


@dataclass(frozen=True, slots=True)
class CollaborationService:
    uid: str
    thread_id: str
    run_id: str

    async def _caller(self, db: AsyncSession) -> AgentRun:
        parent = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(
            self.thread_id, self.uid, for_update=True,
        )
        runs = AgentRunRepository(db)
        caller = await runs.lock_user_run(run_id=self.run_id, uid=self.uid, thread_id=self.thread_id)
        if parent is None or caller is None or caller.agent_session_id != parent.id or caller.agent_status != "running":
            raise ValueError("当前执行已停止或会话不可用")
        if caller.turn_id:
            turn = await AgentTurnRepository(db).lock_turn(caller.turn_id)
            if not turn or turn.agent_session_id != parent.id or turn.status != "running" or turn.current_run_id != caller.id:
                raise ValueError("当前执行段已失效")
        owner = run_owner.get()
        if owner and (await runs.check_run_stopped(self.run_id, worker_id=owner)).stopped:
            raise ValueError("当前执行已失去租约")
        return caller

    async def list_agents(self) -> list[dict]:
        async with session_context() as db:
            await self._caller(db)
            agents = await AgentRepository(db).list_agents()
            return [{"slug": a.slug, "name": a.name, "description": a.description} for a in agents]

    async def list_sessions(self) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            return await session_tree(db, await db.get(AgentSession, caller.agent_session_id), direct=True)

    async def submit(
        self, *, tool_call_id: str, description: str, agent_slug: str | None = None,
        thread_id: str | None = None, name: str | None = None, mode: str = "child", target: str | None = None,
    ) -> dict:
        """同一 Turn 重放工具时复用输入。向忙碌中的子会话追加工作只排队。"""
        if not tool_call_id or not description.strip() or mode not in {"child", "root"}:
            raise ValueError("请提供工具标识、有效任务描述及创建模式")
        if target is not None and (not target or thread_id is not None):
            raise ValueError("请指定一个目标子会话")
        if (target is not None or thread_id is not None) and (
            thread_id == "" or agent_slug is not None or name is not None or mode != "child"
        ):
            raise ValueError("追加任务只能指定已有子会话")
        async with session_context() as db:
            caller = await self._caller(db)
            parent = await db.get(AgentSession, caller.agent_session_id)
            turns = AgentTurnRepository(db)
            requests = AgentRunRequestRepository(db)
            runs = AgentRunRepository(db)
            if target:
                path = target if target.startswith("/") else f"{parent.cooperation_path or '/root'}/{target}"
                resolved = await turns.get_child(caller, path, by_path=True)
                if not resolved:
                    raise ValueError("找不到指定的直属子会话")
                thread_id = resolved.thread_id
            key = f"{self.uid}:{caller.turn_id or self.run_id}:{tool_call_id}"
            input_id = sha256(key.encode()).hexdigest()
            fingerprint = intent_hash({
                "agent": agent_slug, "target": thread_id, "name": name, "mode": mode, "description": description,
            })
            existing = await requests.get_run_request_by_request_id(input_id)
            if existing is not None:
                config = existing.agent_request_config or {}
                if existing.uid != self.uid or config.get("intent") != fingerprint or config.get("sender") != self.thread_id:
                    raise ValueError("工具调用标识冲突")
                member = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(existing.thread_id, self.uid)
                if member is None or (mode == "child" and await turns.get_child(caller, member.thread_id) is None):
                    raise ValueError("目标会话不可用")
                return await _input_receipt(db, existing, member)

            # 兼容升级前直接创建的委派执行，防止旧 checkpoint 重启时再次创建。
            legacy = await runs.get_run_by_request_id(input_id)
            if legacy is not None:
                message = await db.get(Message, legacy.trigger_message_id) if legacy.trigger_message_id else None
                if (legacy.uid != self.uid or legacy.run_type != "subagent" or mode != "child" or name is not None
                        or (thread_id and legacy.thread_id != thread_id) or (agent_slug and legacy.agent_id != agent_slug)
                        or (legacy.run_metadata or {}).get("tool_call_id") != tool_call_id or message is None
                        or message.content != description or message.agent_run_id != legacy.id
                        or not await turns.get_child(caller, legacy.thread_id)):
                    raise ValueError("工具调用标识冲突")
                return _receipt(legacy)

            member = await turns.get_child(caller, thread_id) if thread_id else None
            if thread_id and member is None:
                raise ValueError("目标会话不存在或不属于当前会话")
            if member:
                active = await turns.open_for_session(member.id)
                if active and (active.status == "cancel_requested" or (
                    active.status == "waiting" and (active.waitpoint or {}).get("kind") != "cooperation"
                )):
                    raise ValueError("目标会话正在取消或等待人工回答")
            slug = member.agent_id if member else agent_slug or caller.agent_id
            agent = await AgentRepository(db).get_by_slug_for_run_type(
                slug=slug, run_type="chat" if mode == "root" else "subagent",
            )
            if agent is None:
                raise ValueError("协作 Agent 不存在、已停用或不可公开运行")
            inherited = (caller.run_metadata or {}).get("model_spec")
            selected = (member.agent_session_metadata or {}).get("model_spec") if member else None
            if not selected:
                selected = (agent.agent_config or {}).get("model_spec") if agent_slug or member else inherited
            model = (await get_enabled_model(db, selected or inherited, category="chat")).model_ref
            if member is None:
                member = await create_member(
                    db, parent=parent, caller=caller, agent=agent, name=name if name is not None else f"task-{input_id[:12]}",
                    mode=mode, request_id=input_id, model=model, inherit=agent_slug is None,
                )
            message = await AgentMessageRepository(db).create_agent_input_message(
                agent_session_id=member.id, content=description, request_id=input_id,
            )
            message.status = "queued"
            queue = AgentRunRequestQueueRepository(db)
            request = await requests.create_agent_run_request(
                request_id=input_id, uid=self.uid, thread_id=member.thread_id, agent_id=agent.slug,
                trigger_message_id=message.id, dispatch_policy="enqueue", status="queued",
                queue_seq=await queue.get_next_queue_seq(member.thread_id),
                agent_request_config={
                    "model_spec": model, "tool_call_id": tool_call_id, "intent": fingerprint,
                    "sender": self.thread_id, "delegated_by": caller.id if mode == "child" else None,
                },
            )
            run, _ = await dispatch_head_in_transaction(
                db=db, agent_session=member, skip_model_check_request_id=input_id,
            )
            await db.commit()
            if run is not None:
                await enqueue_committed_run(db, run)
            return await _input_receipt(db, request, member)

    async def inspect_inputs(self, input_ids: list[str]) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            results = []
            for input_id in dict.fromkeys(input_ids):
                item = await AgentRunRequestRepository(db).get_run_request_by_request_id(input_id)
                if not item or item.uid != self.uid or (item.agent_request_config or {}).get("sender") != self.thread_id:
                    raise ValueError("输入不存在或不属于当前会话")
                child = await AgentTurnRepository(db).get_child(caller, item.thread_id)
                if child is None:
                    raise ValueError("目标会话不可用")
                receipt = await _input_receipt(db, item, child)
                if receipt["turn_id"]:
                    receipt.update(await _inspect_turn(db, caller, receipt["turn_id"]))
                else:
                    receipt["terminal"] = item.status in {"cancelled", "failed", "rejected"}
                results.append(receipt)
            return results

    async def inspect_turns(self, turn_ids: list[str]) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            return [await _inspect_turn(db, caller, key) for key in dict.fromkeys(turn_ids)]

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


async def _input_receipt(db, request, member) -> dict:
    run = await db.get(AgentRun, request.dispatched_run_id) if request.dispatched_run_id else None
    return {
        **identity(member), "input_id": request.request_id,
        "turn_id": run.turn_id if run else None, "run_id": run.id if run else None,
        "status": run.agent_status if run else request.status,
    }


async def _inspect_turn(db, caller, turn_id) -> dict:
    turn, run = await _target(AgentTurnRepository(db), caller, turn_id)
    item = {**_receipt(run), "status": turn.status, "terminal": turn.status in TURN_TERMINAL}
    if turn.status == "completed" and turn.result_run_id:
        message = await AgentMessageRepository(db).get_run_result_message(turn.result_run_id)
        item["result"] = message.content if message else None
    if turn.status == "waiting":
        item["interrupt"] = (run.run_metadata or {}).get("interrupt")
    if turn.status == "failed":
        item["error"] = run.error
    return item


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
