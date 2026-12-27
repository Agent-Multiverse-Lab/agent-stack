"""Docker 执行登记。仅在沙箱服务确认实例消失后删除。"""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, String, false
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class DockerSandbox(Base):
    __tablename__ = "docker_sandbox"

    # 不随会话级联删除。即使 Run 已移除，仍需根据物理 ID 清理已登记的容器。
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    generation: Mapped[str] = mapped_column(String(32), default=lambda: uuid4().hex, unique=True)
    container_id: Mapped[str] = mapped_column(String(64), unique=True)
    owner: Mapped[str] = mapped_column(String(128))
    cleanup_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())


class DockerCommand(Base):
    """只保存未确认结束的命令。删除容器登记时级联回收。"""

    __tablename__ = "docker_command"

    command_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("docker_sandbox.run_id", ondelete="CASCADE"), index=True)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
