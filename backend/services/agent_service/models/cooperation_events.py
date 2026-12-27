"""协作消息和轮次状态通知，按同一用户的发布顺序消费。"""

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, Index, Integer, String, Text, UniqueConstraint, func

from backend.infrastructure.database.base import Base


class CooperationEvent(Base):
    __tablename__ = "cooperation_event"
    __table_args__ = (
        UniqueConstraint("uid", "sender_thread_id", "event_key", name="uq_cooperation_event_sender_key"),
        CheckConstraint(
            "(kind = 'message' AND recipient_thread_id IS NOT NULL AND content IS NOT NULL AND status IS NULL) OR "
            "(kind = 'turn_status' AND recipient_thread_id IS NULL AND content IS NULL AND status IS NOT NULL)",
            name="ck_cooperation_event_payload",
        ),
        Index("ix_cooperation_event_recipient", "uid", "recipient_thread_id", "id"),
        Index("ix_cooperation_event_sender", "uid", "sender_thread_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id = Column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    # 保存事件发生时的不可变标识。双向投递不对目标会话取外键锁，读取时重新校验归属。
    uid = Column(String(64), nullable=False)
    sender_thread_id = Column(String(64), nullable=False)
    recipient_thread_id = Column(String(64))
    turn_id = Column(String(64), nullable=False)
    run_id = Column(String(64), nullable=False)
    event_key = Column(String(64), nullable=False)
    kind = Column(String(16), nullable=False)
    content = Column(Text)
    status = Column(String(32))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
