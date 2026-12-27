"""用户级命令限制与沙箱服务短期操作。"""

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class SandboxSettings(Base):
    __tablename__ = "sandbox_settings"
    __table_args__ = (
        CheckConstraint("execute_seconds > 0", name="ck_sandbox_execute_positive"),
        CheckConstraint("idle_seconds IS NULL OR idle_seconds > execute_seconds + 10", name="ck_sandbox_idle_margin"),
    )

    uid: Mapped[str] = mapped_column(ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    execute_seconds: Mapped[int]
    idle_seconds: Mapped[int | None]


class SandboxOperation(Base):
    """每位用户至多保留最近一条 Cube 操作。实例与凭据始终留在沙箱服务。"""

    __tablename__ = "sandbox_operation"

    uid: Mapped[str] = mapped_column(ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(16))
    generation: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    claimed: Mapped[bool]
    result: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
