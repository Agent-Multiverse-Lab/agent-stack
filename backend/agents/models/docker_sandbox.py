"""Docker 执行登记。仅在沙箱服务确认实例消失后删除。"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, String, false
from sqlalchemy.orm import Mapped, mapped_column

from backend.database.base import Base


class DockerSandbox(Base):
    __tablename__ = "docker_sandbox"
    __table_args__ = (
        CheckConstraint(
            "(command_id IS NULL) = (deadline IS NULL)", name="ck_docker_sandbox_deadline",
        ),
    )

    # 不随会话级联删除。即使 Run 已移除，仍需根据物理 ID 清理已登记的容器。
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    generation: Mapped[str] = mapped_column(String(32), default=lambda: uuid4().hex, unique=True)
    container_id: Mapped[str] = mapped_column(String(64), unique=True)
    owner: Mapped[str] = mapped_column(String(128))
    command_id: Mapped[str | None] = mapped_column(String(32))
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleanup_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
