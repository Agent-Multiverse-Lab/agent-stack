"""从冻结输入创建执行段，提交后投递，巡检时补派。"""

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentInput, AgentRun, AgentSession, Attachment
from backend.infrastructure.database.session import session_context
from backend.infrastructure.observability import logger
from backend.infrastructure.queue.agent_runs import enqueue_agent_run
from backend.services.agent_service.execution.input_config import read_config_snapshot
from backend.services.agent_service.execution.queue_control import get_thread_queue_state
from backend.services.agent_service.execution.run_creation import RunCreation
from backend.services.agent_service.execution.runtime_cleanup import has_pending_cleanup
from backend.services.agent_service.repositories import AgentInputQueueRepository, AgentInputRepository, AgentRunRepository, AgentSessionRepository
from backend.services.agent_service.repositories.cooperation_runtime import is_tree_stopped
from backend.services.model_service import get_enabled_model


async def enqueue_committed_run(
    db: AsyncSession,
    run: AgentRun,
    *,
    enqueue_fn: Callable[[str], Awaitable[None]] | None = None,
) -> AgentRun:
    """提交后通知 ARQ。通知丢失由巡检按原 ID 补投，响应丢失时保留 Worker 的认领。"""
    enqueue = enqueue_fn or enqueue_agent_run
    try:
        await enqueue(str(run.id))
    except Exception:
        logger.exception("投递未确认，将按数据库状态补投：run_id=%s", run.id)
        return await AgentRunRepository(db).get_run(str(run.id)) or run
    return run


def _is_active_run_unique_conflict(exc: IntegrityError) -> bool:
    orig = getattr(exc, "orig", None)
    cause = getattr(orig, "__cause__", None)
    constraint = getattr(orig, "constraint_name", None) or getattr(
        cause, "constraint_name", None
    )
    if constraint in {"uq_agent_run_one_executing_per_thread", "uq_agent_turn_one_open_per_session"}:
        return True
    detail = str(orig or exc)
    return "uq_agent_run_one_executing_per_thread" in detail or "uq_agent_turn_one_open_per_session" in detail or (
        "UNIQUE constraint failed" in detail and ("agent_run.thread_id" in detail or "agent_turn.agent_session_id" in detail)
    )


async def dispatch_request_to_run(
    db: AsyncSession,
    *,
    request: AgentInput,
    agent_session: AgentSession,
    attachments: list[Attachment],
    run_metadata: dict[str, Any],
    run_id: str | None = None,
) -> AgentRun | None:
    """在 savepoint 内将 AgentInput 落库转换为 AgentRun，冲突时保留 queued。"""
    try:
        async with db.begin_nested():
            return await RunCreation(db).dispatch_request(
                agent_session, request, attachments=attachments, run_metadata=run_metadata, run_id=run_id,
            )
    except IntegrityError as exc:
        if not _is_active_run_unique_conflict(exc):
            raise
        logger.info(
            "AgentRun 单活约束冲突，保留等待区请求：request_id=%s thread_id=%s",
            request.request_id,
            request.thread_id,
        )
        return None


async def dispatch_head_in_transaction(
    *,
    db: AsyncSession,
    agent_session: AgentSession,
    allow_paused: bool = False,
    expected_request_id: str | None = None,
    skip_model_check_request_id: str | None = None,
) -> tuple[AgentRun | None, str | None]:
    """在已持会话锁事务内按队头顺序尝试转换为 AgentRun，跳过并收敛毒丸请求。"""
    queue_repo = AgentInputQueueRepository(db)
    uid = str(agent_session.uid)
    thread_id = str(agent_session.thread_id)
    last_poison_error: str | None = None
    if agent_session.queue_paused or await is_tree_stopped(db, agent_session) or await has_pending_cleanup(db, thread_id):
        return None, None

    while True:
        head = await queue_repo.pop_next_queued_for_thread(thread_id)
        if head is None:
            return None, last_poison_error
        if expected_request_id is not None and str(head.request_id) != expected_request_id:
            return None, last_poison_error

        config = dict(head.agent_request_config or {})
        source = config.get("delegated_by")
        if source:
            runs = AgentRunRepository(db)
            parent = await runs.get_run(source)
            # 委派通过授权并持久接受后，来源轮次的结束或取消不撤销目标会话的输入。
            if not parent or parent.uid != uid or parent.thread_id != config.get("sender"):
                await queue_repo.cancel_queued_request(head.request_id, uid=uid)
                continue
        state = await get_thread_queue_state(
            db=db,
            uid=uid,
            thread_id=thread_id,
            head=head,
            head_loaded=True,
        )
        # 已授权的下一条委派可在上一轮失败后继续，不能绕过显式整树停止。
        if allow_paused or source:
            if state.status not in {"paused", "ready"}:
                return None, last_poison_error
        elif state.status != "ready":
            return None, last_poison_error

        run_metadata = {
            **{k: v for k, v in config.items() if k not in {"intent", "sender", "delegated_by"}},
            "request_id": str(head.request_id),
        }
        try:
            if head.request_id != skip_model_check_request_id:
                await get_enabled_model(db, read_config_snapshot(run_metadata).get("model_spec"), category="chat")
            attachments = await AgentInputRepository(db).load_attachments(head)
        except (LookupError, ValueError) as exc:
            if head.dispatch_policy == "reject":
                # 立即派发仍在接收事务内，校验错误直接返回提交方。
                raise
            last_poison_error = str(exc)
            logger.warning("等待区输入校验失败：request_id=%s error=%s", head.request_id, last_poison_error)
            await queue_repo.mark_failed(str(head.request_id), error=last_poison_error)
            if expected_request_id is not None:
                return None, last_poison_error
            continue
        run = await dispatch_request_to_run(
            db, request=head, agent_session=agent_session, attachments=attachments, run_metadata=run_metadata,
        )
        return run, last_poison_error


async def dispatch_accepted_input(
    db: AsyncSession, item: AgentInput, *, allow_paused: bool = False, replay: bool = False,
) -> AgentRun | None:
    """接收与调度间可能有其他消费者。按会话、输入的顺序重新加锁并刷新原输入。"""
    session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(
        thread_id=item.thread_id, user_id=item.uid, for_update=True,
    )
    if session is None:
        raise LookupError("会话或输入已删除")
    locked = await AgentInputRepository(db).lock_by_id(item.request_id)
    if locked is None or locked.uid != session.uid or locked.thread_id != session.thread_id:
        raise LookupError("会话或输入已删除")
    if locked.status != "queued":
        return None
    run, _ = await dispatch_head_in_transaction(
        db=db, agent_session=session, allow_paused=allow_paused,
        expected_request_id=locked.request_id if replay else None,
        skip_model_check_request_id=None if replay else locked.request_id,
    )
    return run


async def dispatch_next_queued_request(thread_id: str) -> AgentRun | None:
    """在会话行锁下仅对 ready 状态出队队头请求，跳过毒丸，提交后投入 ARQ。"""
    async with session_context() as db:
        agent_session = await db.scalar(
            select(AgentSession)
            .where(
                AgentSession.thread_id == thread_id,
                AgentSession.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if agent_session is None:
            return None
        run, last_poison_error = await dispatch_head_in_transaction(
            db=db,
            agent_session=agent_session,
            allow_paused=False,
        )
        if run is None:
            if last_poison_error is not None:
                await db.commit()
            return None
        await db.commit()
        return await enqueue_committed_run(db, run)


async def recover_ready_queued_requests() -> list[str]:
    """扫描存在 queued 请求的会话，仅对 ready 状态补派发队头。"""
    async with session_context() as db:
        thread_ids = await AgentInputQueueRepository(
            db
        ).list_threads_with_queued_requests()

    dispatched_run_ids: list[str] = []
    failures = 0
    for thread_id in thread_ids:
        try:
            run = await dispatch_next_queued_request(thread_id)
            if run is not None:
                dispatched_run_ids.append(str(run.id))
        except Exception:
            failures += 1
            logger.exception("恢复派发等待区请求失败：thread_id=%s", thread_id)
    if failures:
        raise RuntimeError(f"{failures} 个会话未能恢复排队输入")
    return dispatched_run_ids
