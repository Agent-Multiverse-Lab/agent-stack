"""账户的沙箱命令配置。"""

from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base
from backend.infrastructure.database.credential_types import EncryptedHeaders


class AgentEnvironment(Base):
    """整份变量表加密，版本号用于防止旧页面覆盖配置。"""

    __tablename__ = "agent_environment"

    uid: Mapped[str] = mapped_column(ForeignKey("user.uid", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int]
    variables: Mapped[dict[str, str]] = mapped_column(EncryptedHeaders)
