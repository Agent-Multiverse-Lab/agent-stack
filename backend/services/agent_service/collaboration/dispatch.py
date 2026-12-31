"""按有效运行身份和会话所有者执行协作，每次工具调用使用独立事务。"""

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentSession, AgentTurn, Message
from backend.infrastructure.database.session import session_context
from backend.sandbox.transport import run_owner
from backend.services.agent_service.collaboration.events import CooperationEvents
from backend.services.agent_service.collaboration.runtime import require_tree_running
from backend.services.agent_service.collaboration.sessions import create_member, identity, resolve_target, session_directory
from backend.services.agent_service.execution.input_config import input_snapshot, read_config_snapshot, session_config
from backend.services.agent_service.execution.input_messages import build_agent_input_msg
from backend.services.agent_service.execution.runs import request_cancel_agent_run
from backend.services.agent_service.execution.scheduler import dispatch_accepted_input, enqueue_committed_run
from backend.services.agent_service.receipts import intent_hash
from backend.services.agent_service.repositories import (
    AgentInputQueueRepository,
    AgentInputRepository,
    AgentMessageRepository,
    AgentRepository,
    AgentRunRepository,
    AgentSessionRepository,
    AgentTurnRepository,
)
from backend.services.agent_service.repositories.agent_turn_repository import TURN_TERMINAL
from backend.services.model_service import get_enabled_model


@dataclass(frozen=True, slots=True)
class CollaborationService(CooperationEvents):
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
        if parent.tree_root_thread_id not in (None, parent.thread_id) and not await db.scalar(
            AgentSessionRepository.accessible_sessions(self.uid).where(AgentSession.id == parent.id)
        ):
            raise ValueError("当前成员已脱离协作树")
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

    async def list_sessions(self, scope: Literal["project", "all"] = "project", offset: int = 0) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            return await session_directory(db, await db.get(AgentSession, caller.agent_session_id), scope, offset)

    async def _lock_pair(self, db: AsyncSession, target: str) -> tuple[AgentRun, AgentSession]:
        """双方会话按同一顺序加锁，再复核发送方租约和目标归属，避免双向派发锁序相反。"""
        sessions = AgentSessionRepository(db)
        sender = await sessions.get_agent_session_by_thread_id_for_user(self.thread_id, self.uid)
        if sender is None:
            raise ValueError("当前会话不可用")
        try:
            recipient = await resolve_target(db, sender, target)
        except LookupError as exc:
            raise ValueError("目标会话不可用") from exc
        if recipient.id == sender.id:
            raise ValueError("不能向本会话派发任务，请选择直属子会话或其他会话")
        locked = (await db.execute(
            select(AgentSession).where(
                AgentSession.uid == self.uid, AgentSession.deleted_at.is_(None),
                AgentSession.id.in_([sender.id, recipient.id]),
            ).order_by(AgentSession.id).with_for_update().execution_options(populate_existing=True)
        )).scalars().all()
        if len(locked) != 2:
            raise ValueError("目标会话不可用")
        caller = await self._caller(db)
        if not await db.scalar(sessions.accessible_sessions(self.uid).where(AgentSession.id == recipient.id)):
            raise ValueError("目标会话不可用")
        return caller, recipient

    async def submit(
        self, *, tool_call_id: str, description: str, agent_slug: str | None = None,
        thread_id: str | None = None, name: str | None = None, mode: str = "child", target: str | None = None,
    ) -> dict:
        """同一 Turn 重放工具时复用输入。向忙碌的成员或独立会话追加工作只排队。"""
        if not tool_call_id or not description.strip() or mode not in {"child", "root"}:
            raise ValueError("请提供工具标识、有效任务描述及创建模式")
        if target is not None and (not target or thread_id is not None):
            raise ValueError("请指定一个目标会话")
        if (target is not None or thread_id is not None) and (
            thread_id == "" or agent_slug is not None or name is not None or mode != "child"
        ):
            raise ValueError("追加任务只能指定已有会话")
        async with session_context() as db:
            member = None
            if target or thread_id:
                caller, member = await self._lock_pair(db, target or thread_id)
                thread_id = member.thread_id
            else:
                caller = await self._caller(db)
            parent = await db.get(AgentSession, caller.agent_session_id)
            turns = AgentTurnRepository(db)
            requests = AgentInputRepository(db)
            runs = AgentRunRepository(db)
            key = f"{self.uid}:{caller.turn_id or self.run_id}:{tool_call_id}"
            input_id = sha256(key.encode()).hexdigest()
            fingerprint = intent_hash({
                "agent": agent_slug, "target": thread_id, "name": name, "mode": mode, "description": description,
            })
            existing = await requests.get_by_id(input_id)
            if existing is not None:
                config = existing.agent_request_config or {}
                if existing.uid != self.uid or config.get("intent") != fingerprint or config.get("sender") != self.thread_id:
                    raise ValueError("工具调用标识冲突")
                member = await db.scalar(
                    AgentSessionRepository.accessible_sessions(self.uid).where(AgentSession.thread_id == existing.thread_id)
                )
                if member is None:
                    raise ValueError("目标会话不可用")
                if existing.status == "queued":
                    await db.commit()
                    run = await dispatch_accepted_input(db, existing, replay=True)
                    await db.commit()
                    if run is not None:
                        await enqueue_committed_run(db, run)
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

            await require_tree_running(db, parent)
            if member:
                await require_tree_running(db, member)
                active = await turns.open_for_session(member.id)
                if active and (active.status == "cancel_requested" or (
                    active.status == "waiting" and (active.waitpoint or {}).get("kind") != "cooperation"
                )):
                    raise ValueError("目标会话正在取消或等待人工回答")
            slug = member.agent_id if member else agent_slug or caller.agent_id
            is_child = mode == "child" if member is None else bool(
                member.tree_root_thread_id and member.tree_root_thread_id != member.thread_id
            )
            agent = await AgentRepository(db).get_by_slug_for_run_type(
                slug=slug, run_type="subagent" if is_child else "chat",
            )
            if agent is None:
                raise ValueError("协作 Agent 不存在、已停用或不可公开运行")
            caller_config = read_config_snapshot(caller.run_metadata)
            if member is not None:
                snapshot = member.config_snapshot
            else:
                snapshot = session_config(agent) if agent_slug else caller_config
            selected = snapshot.get("model_spec") or caller_config.get("model_spec")
            model = (await get_enabled_model(db, selected, category="chat")).model_ref
            if member is None:
                member = await create_member(
                    db, parent=parent, caller=caller, agent=agent, name=name if name is not None else f"task-{input_id[:12]}",
                    mode=mode, request_id=input_id, config_snapshot={**snapshot, "model_spec": model, "tool_approval_mode": "default"},
                )
            # 只向同一协作树、同一目录的子任务传递本轮信任，独立会话保持默认审批。
            same_scope = (
                is_child and member.tree_root_thread_id == (parent.tree_root_thread_id or parent.thread_id)
                and member.workdir_path == parent.workdir_path
            )
            approval_mode = caller_config.get("tool_approval_mode", "default") if same_scope else "default"
            queue = AgentInputQueueRepository(db)
            request = await requests.create(
                request_id=input_id, uid=self.uid, thread_id=member.thread_id, agent_id=agent.slug,
                message=build_agent_input_msg(query=description), dispatch_policy="enqueue", status="queued",
                queue_seq=await queue.get_next_queue_seq(member.thread_id),
                agent_request_config={
                    "config_snapshot": input_snapshot(member.config_snapshot, model, {"tool_approval_mode": approval_mode}),
                    "tool_call_id": tool_call_id, "intent": fingerprint,
                    "sender": self.thread_id, "delegated_by": caller.id if is_child else None,
                },
            )
            await db.commit()
            run = await dispatch_accepted_input(db, request)
            await db.commit()
            if run is not None:
                await enqueue_committed_run(db, run)
            return await _input_receipt(db, request, member)

    async def inspect_inputs(self, input_ids: list[str]) -> list[dict]:
        async with session_context() as db:
            caller = await self._caller(db)
            results = []
            for input_id in dict.fromkeys(input_ids):
                item = await AgentInputRepository(db).get_by_id(input_id)
                if not item or item.uid != self.uid:
                    raise ValueError("输入不存在或不属于当前用户")
                child = await db.scalar(
                    AgentSessionRepository.accessible_sessions(self.uid).where(AgentSession.thread_id == item.thread_id)
                )
                if child is None or child.id == caller.agent_session_id:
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
            thread_id = await db.scalar(
                select(AgentSession.thread_id).join(AgentTurn, AgentTurn.agent_session_id == AgentSession.id)
                .where(AgentTurn.id == turn_id, AgentSession.uid == self.uid, AgentSession.deleted_at.is_(None))
            )
            if not thread_id:
                raise ValueError("任务不存在或不属于当前用户")
            caller, member = await self._lock_pair(db, thread_id)
            turn, run = await _target(AgentTurnRepository(db), caller, turn_id)
            if turn.agent_session_id != member.id:
                raise ValueError("任务与目标会话不匹配")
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
        raise ValueError("任务不存在或不属于当前用户")
    return target


def _receipt(run: AgentRun) -> dict:
    return {
        "turn_id": run.turn_id,
        "thread_id": run.thread_id,
        "run_id": run.id,
        "agent_slug": run.agent_id,
        "status": run.agent_status,
    }
