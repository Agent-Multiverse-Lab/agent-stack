"""全站网页工具设置。"""

from sqlalchemy import CheckConstraint, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.infrastructure.database.base import Base


class WebSearchSettings(Base):
    __tablename__ = "web_search_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_web_search_singleton"),
        CheckConstraint("search IN ('tavily', 'deepseek', 'doubao')", name="ck_web_search_provider"),
        CheckConstraint("\"fetch\" IN ('tavily', 'deepseek')", name="ck_web_fetch_provider"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    search: Mapped[str | None] = mapped_column(String(16))
    fetch: Mapped[str | None] = mapped_column(String(16))
    tavily_ciphertext: Mapped[str | None] = mapped_column(Text)
    deepseek_ciphertext: Mapped[str | None] = mapped_column(Text)
    doubao_ciphertext: Mapped[str | None] = mapped_column(Text)
