"""个人 API 密钥的不可逆凭据与授权状态。"""

from datetime import datetime
from typing import Literal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base

KeyAccess = Literal["agents", "knowledge"]


class PersonalApiKey(Base):
    __tablename__ = "personal_api_key"
    __table_args__ = (
        UniqueConstraint("uid", "request_id", name="uq_personal_api_key_request"),
        CheckConstraint("access_level IN ('agents', 'knowledge')", name="ck_personal_api_key_access"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(ForeignKey("user.uid", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(36))
    password_version: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(80))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    key_prefix: Mapped[str] = mapped_column(String(12))
    access_level: Mapped[KeyAccess] = mapped_column(String(16))
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
