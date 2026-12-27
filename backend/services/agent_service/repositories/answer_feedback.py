"""会话内的评价和管理员汇总共用最终回答的归属条件。"""

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, AgentSession, AgentTurn, AnswerFeedback, Message
from backend.services.agent_service.schemas import AnswerFeedbackValue, FeedbackRating


def _answers():
    return (
        select(Message.id)
        .join(AgentSession, AgentSession.id == Message.agent_session_id)
        .join(AgentRun, AgentRun.id == Message.agent_run_id)
        .join(AgentTurn, AgentTurn.id == AgentRun.turn_id)
        .where(
            AgentSession.deleted_at.is_(None),
            AgentRun.uid == AgentSession.uid,
            AgentRun.thread_id == AgentSession.thread_id,
            AgentRun.agent_session_id == AgentSession.id,
            AgentTurn.agent_session_id == AgentSession.id,
            AgentTurn.status == "completed",
            AgentTurn.result_run_id == AgentRun.id,
            AgentTurn.current_run_id == AgentRun.id,
            AgentRun.agent_status == "completed",
            AgentRun.output_message_id == Message.id,
            Message.role.in_(("ai", "assistant")),
            Message.message_type == "text",
            Message.status == "completed",
            Message.execution_status.is_(None) | (Message.execution_status == "completed"),
        )
    )


async def page_feedback(db: AsyncSession, session: AgentSession, message_ids: list[int]) -> dict[int, dict | None]:
    """键存在表示这条消息可评价，空值表示本人尚未评价。"""
    if not message_ids:
        return {}
    rows = await db.execute(
        _answers()
        .outerjoin(AnswerFeedback, AnswerFeedback.message_id == Message.id)
        .add_columns(AnswerFeedback.rating, AnswerFeedback.reason)
        .where(AgentSession.id == session.id, AgentSession.uid == session.uid, Message.id.in_(message_ids))
    )
    return {
        message_id: {"rating": rating, "reason": reason} if rating else None
        for message_id, rating, reason in rows
    }


async def set_feedback(
    db: AsyncSession, session: AgentSession, message_id: int, feedback: AnswerFeedbackValue | None,
) -> None:
    # 和归档共用会话锁，同一回答的提交与撤销串行生效。
    target = _answers().where(
        AgentSession.id == session.id, AgentSession.uid == session.uid, Message.id == message_id,
    ).with_for_update(of=AgentSession)
    if await db.scalar(target) is None:
        raise LookupError("回答不存在或无法评价")
    if feedback is None:
        await db.execute(delete(AnswerFeedback).where(AnswerFeedback.message_id == message_id))
        return
    values = feedback.model_dump()
    statement = insert(AnswerFeedback).values(message_id=message_id, **values)
    await db.execute(statement.on_conflict_do_update(index_elements=[AnswerFeedback.message_id], set_=values))


async def list_feedback(db: AsyncSession, *, rating: FeedbackRating | None, before: int | None, limit: int) -> dict:
    """独立游标仅用于翻页，避免把会话标识或原文带入管理响应。"""
    query = (
        _answers()
        .join(AnswerFeedback, AnswerFeedback.message_id == Message.id)
        .with_only_columns(AnswerFeedback.id, AnswerFeedback.rating, AnswerFeedback.reason, maintain_column_froms=True)
    )
    if rating:
        query = query.where(AnswerFeedback.rating == rating)
    if before is not None:
        query = query.where(AnswerFeedback.id < before)
    rows = (await db.execute(query.order_by(AnswerFeedback.id.desc()).limit(limit + 1))).all()
    return {
        "items": [{"rating": row.rating, "reason": row.reason} for row in rows[:limit]],
        "next_before": rows[limit - 1].id if len(rows) > limit else None,
    }
