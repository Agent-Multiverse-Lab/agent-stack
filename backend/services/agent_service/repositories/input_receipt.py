"""调用方在会话锁内接收命令，与业务变更共用一个事务。"""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.agent_service.models.inputs import AgentInputReceipt
from backend.services.agent_service.receipts import intent_hash, require_replay


class AgentInputReceiptRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_for_scope(self, uid: str, thread_id: str, key: str) -> AgentInputReceipt | None:
        return await self.db.scalar(select(AgentInputReceipt).where(
            AgentInputReceipt.uid == uid, AgentInputReceipt.thread_id == thread_id,
            AgentInputReceipt.idempotency_key == key,
        ))

    async def accept_locked(
        self, uid: str, thread_id: str, key: str | None, event_type: str, intent: dict,
    ) -> tuple[AgentInputReceipt | None, bool]:
        """返回已有回执或待保存的新回执，调用方确认接受操作时才将它加入事务。"""
        if key is None:
            return None, False
        if not 1 <= len(key) <= 128 or not key.strip():
            raise ValueError("Idempotency-Key 必须为 1 到 128 个字符")
        fingerprint = intent_hash(intent)
        existing = await self.get_for_scope(uid, thread_id, key)
        if existing is not None:
            require_replay(existing, event_type, fingerprint)
            return existing, True
        receipt = AgentInputReceipt(
            id=str(uuid4()), uid=uid, thread_id=thread_id, idempotency_key=key,
            event_type=event_type, intent_hash=fingerprint,
        )
        return receipt, False
