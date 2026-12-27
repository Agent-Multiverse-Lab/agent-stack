"""应用及终端用户映射。调用凭据只保存摘要和展示尾号。"""

from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint, func

from backend.infrastructure.database.base import Base


class ApiApplication(Base):
    __tablename__ = "api_application"
    __table_args__ = (UniqueConstraint("owner_uid", "name", name="uq_api_application_owner_name"),)

    id = Column(String(32), primary_key=True, default=lambda: uuid4().hex)
    owner_uid = Column(String(64), ForeignKey("user.uid"), nullable=False)
    name = Column(String(80), nullable=False)
    agent_id = Column(String(64), nullable=False)
    model_spec = Column(String(256), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AppKey(Base):
    __tablename__ = "api_app_key"

    id = Column(String(32), primary_key=True, default=lambda: uuid4().hex)
    app_id = Column(String(32), ForeignKey("api_application.id"), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False, unique=True)
    suffix = Column(String(6), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))


class AppEndUser(Base):
    __tablename__ = "api_app_user"
    __table_args__ = (UniqueConstraint("app_id", "external_id", name="uq_api_app_user_external"),)

    id = Column(Integer, primary_key=True)
    app_id = Column(String(32), ForeignKey("api_application.id"), nullable=False)
    external_id = Column(String(128), nullable=False)
    uid = Column(String(64), ForeignKey("user.uid"), nullable=False, unique=True)
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
