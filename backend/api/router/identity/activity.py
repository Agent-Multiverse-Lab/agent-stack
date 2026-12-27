"""当前账户的消息活动。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.agent_service.repositories import AgentMessageRepository

from .schemas import MessageActivityDay, MessageActivityResponse

router = APIRouter()


@router.get("/me/message-activity", response_model=MessageActivityResponse)
async def message_activity(current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db)):
    counts = await AgentMessageRepository(session).count_daily_activity(
        uid=current_user.uid, days=365, as_of=datetime.now(UTC),
    )
    return MessageActivityResponse(
        daily_message_counts=[MessageActivityDay(date=day, message_count=count) for day, count in counts.items()],
    )
