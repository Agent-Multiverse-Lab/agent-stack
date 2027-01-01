"""请求级控制器。认证身份、数据库事务和资源校验在同一个请求内复用。"""

from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import agent_response as respond
from backend.infrastructure.database import get_db
from backend.services.agent_service.collaboration.runtime import control_tree
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.event_types import AgentSessionCommandType
from backend.services.agent_service.execution import request_queue as queue
from backend.services.agent_service.execution import requests as request_service
from backend.services.agent_service.execution import runs as run_service
from backend.services.agent_service.execution.turns import TurnService
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository
from backend.services.agent_service.sessions.access import check_expected_root, require_thread
from backend.services.agent_service.sessions.public_resources import resume_response

from .responses import dispatch_response
from .schemas import CancelEvent, ContinueEvent, InputImage, InputText, MessageEvent, ResumeEvent, SessionEvent, TreeControlEvent


class SessionController:
    def __init__(self, user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
        self.user = user
        self.uid = str(user.uid)
        self.db = db
        self.turns = TurnService(db)
        self.receipts = AgentInputReceiptRepository(db)

    async def require_session(self, session_id: str):
        return await respond(require_thread(self.turns.sessions, self.uid, session_id))

    async def require_input(self, session_id: str, input_id: str):
        await self.require_session(session_id)
        item = await queue.get_request_view(db=self.db, uid=self.uid, request_id=input_id)
        if item is None or item.thread_id != session_id:
            raise HTTPException(404, "输入不存在")
        return item

    async def require_run(self, session_id: str, run_id: str):
        session = await self.require_session(session_id)
        run = await self.turns.runs.get_user_run(run_id=run_id, uid=self.uid, thread_id=session_id)
        if run is None or run.agent_session_id != session.id:
            raise HTTPException(404, "执行段不存在")
        return run

    async def receipt(self, session_id: str, key: str) -> dict:
        receipt = await self.receipts.get_for_scope(self.uid, session_id, key)
        if receipt is None:
            raise HTTPException(404, "当前会话回执不存在")
        return {
            "event_id": receipt.id, "event_type": receipt.event_type, "session_id": session_id,
            "input_id": receipt.input_id, "turn_id": receipt.turn_id, "run_id": receipt.run_id,
        }

    async def submit(self, session_id: str, event: SessionEvent, key: str) -> dict:
        if isinstance(event, TreeControlEvent):
            await self.require_session(session_id)
            return await control_tree(
                self.db, uid=self.uid, thread_id=session_id, idempotency_key=key,
                stopped=event.type == AgentSessionCommandType.TREE_STOP,
            )
        if isinstance(event, MessageEvent):
            session = await self.require_session(session_id)
            parts = event.input[0].content
            query = "\n".join(part.text for part in parts if isinstance(part, InputText))
            images = [part.image_url for part in parts if isinstance(part, InputImage)]
            if len(images) > 1:
                raise ValueError("单条消息仅支持一张内联图片，其他图片请使用附件")
            options = event.options
            if not (query.strip() or images or options.attachment_file_ids):
                raise ValueError("请输入消息")
            result = await request_service.submit_agent_run_request(
                db=self.db, current_user=self.user,
                request_input=request_service.SubmitAgentRunRequestInput(
                    thread_id=session_id, agent_id=session.agent_id, idempotency_key=key, query=query,
                    request_metadata={
                        "type": "chat", "attachment_file_ids": options.attachment_file_ids,
                        **options.model_dump(include={"skills"}, exclude_unset=True),
                        **options.model_dump(include={"preload_skills", "tool_approval_mode"}, exclude_none=True),
                    },
                    model_spec=options.model, image_content=images[0] if images else None,
                    dispatch_policy="enqueue" if options.mode == "follow_up" else options.mode,
                ),
            )
            return dispatch_response(result)
        if isinstance(event, (ResumeEvent, CancelEvent)):
            return await self.control_turn(session_id, event, key)
        if isinstance(event, ContinueEvent):
            await self.require_session(session_id)
            run = await queue.continue_thread_queue(
                db=self.db, current_user=self.user, thread_id=session_id, idempotency_key=key,
            )
            return dispatch_response(run)
        await self.require_input(session_id, event.input_id)
        if event.type == AgentSessionCommandType.PROMOTE:
            result = await queue.steer_queued_request(
                db=self.db, current_user=self.user, request_id=event.input_id, idempotency_key=key,
            )
            return result.model_dump()
        return await queue.cancel_queued_request(
            db=self.db, current_user=self.user, request_id=event.input_id, idempotency_key=key,
        )

    async def control_turn(self, session_id: str, event: ResumeEvent | CancelEvent, key: str) -> dict:
        resume = isinstance(event, ResumeEvent)
        if event.turn_id:
            if resume and not event.waitpoint_id:
                raise ValueError("请指定要回答的等待点")
            run = await self.turns.lock_control_target(
                uid=self.uid, thread_id=session_id, turn_id=event.turn_id, expected_run_id=event.expected_run_id,
                waitpoint_id=event.waitpoint_id if resume else None,
                root_thread_id=event.root_thread_id,
            )
        else:
            # 升级前未绑定 Turn 的历史执行也通过事件入口恢复。
            session = await self.require_session(session_id)
            locked = await self.turns.sessions.get_agent_session_by_thread_id_for_user(
                thread_id=session_id, user_id=self.uid, for_update=True,
            )
            if locked is None or locked.id != session.id:
                raise LookupError("会话不存在")
            check_expected_root(locked, event.root_thread_id)
            run = await self.turns.runs.lock_user_run(run_id=event.expected_run_id, uid=self.uid, thread_id=session_id)
            if run is None or run.agent_session_id != locked.id:
                raise LookupError("执行段不存在")
        receipt, replay = await self.receipts.accept_locked(
            self.uid, session_id, key, "turn.resume" if resume else "turn.cancel", event.model_dump(exclude_none=True),
        )
        # 首次回答会为历史执行补建轮次，仅原命令的重试可省略这个新轮次。
        if not event.turn_id and run.turn_id is not None and not replay:
            raise AgentRunConflictError("请指定目标轮次")
        if resume:
            request_id = str(uuid5(NAMESPACE_URL, f"resume:{self.uid}:{session_id}:{key}"))
            successor = await run_service.create_resume_agent_run(
                db=self.db, current_user=self.user, interrupted_run_id=run.id, agent_id=run.agent_id,
                thread_id=session_id, receipt=None if replay else receipt,
                request_metadata={"type": "resume", "request_id": request_id, "resume": {"answers": event.response.answers}},
            )
            return resume_response(successor)
        if replay:
            return {"run_id": run.id, "thread_id": session_id, "agent_id": run.agent_id, "status": await run_service.cancel_status(self.db, run)}
        receipt.run_id, receipt.turn_id = run.id, event.turn_id
        self.db.add(receipt)
        return await run_service.cancel_agent_run(
            run_id=run.id, current_user_id=self.uid, db=self.db,
            allow_subagent=event.turn_id is not None,
        )


Context = Annotated[SessionController, Depends()]
