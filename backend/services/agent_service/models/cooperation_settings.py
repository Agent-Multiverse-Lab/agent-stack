"""管理员保存的协作限制。没有记录时使用部署配置。"""

from sqlalchemy import CheckConstraint, Integer
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class CooperationSettings(Base):
    __tablename__ = "cooperation_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_cooperation_settings_singleton"),
        CheckConstraint("max_cooperation_depth >= 0", name="ck_cooperation_settings_depth"),
        CheckConstraint("max_cooperation_concurrency >= 1", name="ck_cooperation_settings_concurrency"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    max_cooperation_depth: Mapped[int]
    max_cooperation_concurrency: Mapped[int]
