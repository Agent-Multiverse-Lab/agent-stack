"""个人 MCP 连接独立于全局角色与部署服务。"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class PersonalMcp(Base):
    __tablename__ = "personal_mcp"

    uid: Mapped[str] = mapped_column(ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    slug: Mapped[str] = mapped_column(String(20), primary_key=True)
    revision: Mapped[str] = mapped_column(String(32), default=lambda: uuid4().hex)
    settings: Mapped[dict] = mapped_column(JSON)
    encrypted: Mapped[str] = mapped_column(Text, default="")
    credential_set: Mapped[bool] = mapped_column(default=False)
    enabled: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(24), default="untested")
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tools: Mapped[list[str]] = mapped_column(JSON, default=list)
