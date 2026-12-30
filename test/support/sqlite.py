"""为仓储和服务测试提供内存 SQLite 会话。"""

import secrets
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from minio import Minio
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.configs import config
from backend.infrastructure.database.models import (
    Agent,
    AgentInput,
    AgentInputReceipt,
    AgentRun,
    AgentRunExecution,
    AgentSession,
    AgentSessionRelation,
    AgentTurn,
    Attachment,
    Message,
    MessageAttachment,
    ModelProvider,
    Project,
    ToolCall,
    User,
)
from backend.infrastructure.storage import get_storage
from backend.services.model_service.repository import ModelProviderRepository
from test.support.schema import create_test_tables


def configure_test_auth(case: unittest.TestCase, *, admin_emails: str = "") -> None:
    """使用每个用例独立的签名密钥和管理员名单，结束后还原部署配置。"""
    for field in ("jwt_secret", "admin_emails", "jwt_expire_minutes"):
        case.addCleanup(setattr, config, field, getattr(config, field))
    config.jwt_secret = secrets.token_hex(32)
    config.admin_emails = admin_emails
    config.jwt_expire_minutes = 15


class AsyncSessionAdapter:
    """使用同步 SQLite 执行 Repository 的异步接口。"""

    def __init__(self, session: Session):
        self.session = session

    def get_bind(self):
        return self.session.get_bind()

    def add(self, value) -> None:
        self.session.add(value)

    def add_all(self, values):
        self.session.add_all(values)

    async def delete(self, value):
        self.session.delete(value)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement, **kwargs):
        return self.session.execute(statement, **kwargs)

    async def flush(self) -> None:
        self.session.flush()

    async def get(self, model, key, **kwargs):
        return self.session.get(model, key, **kwargs)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def close(self):
        self.session.close()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    @asynccontextmanager
    async def begin_nested(self):
        with self.session.begin_nested():
            yield

    async def refresh(self, value) -> None:
        self.session.refresh(value)


def chat_provider(*models):
    return ModelProvider(
        provider_id="test", name="Test", base_url="http://localhost/v1",
        protocol="openai_compatible", is_enabled=True,
        enabled_models=[{"model_id": name, "category": "chat", "capabilities": []} for name in models],
    )


class SQLiteChatTestCase(unittest.IsolatedAsyncioTestCase):
    """使用临时工作区和真实会话、用户、模型表，不访问开发数据库。"""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.addCleanup(setattr, config, "save_dir", config.save_dir)
        self.addCleanup(setattr, config, "default_chat_model", config.default_chat_model)
        config.save_dir = str(self.root)
        config.default_chat_model = ""

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(
                connection, User, Agent, ModelProvider, Project, AgentSession, AgentSessionRelation, AgentTurn,
                AgentRun, AgentRunExecution, AgentInput, AgentInputReceipt, Message, ToolCall, Attachment, MessageAttachment,
            )
        self.session = Session(engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.session.add_all([
            User(id=i, uid=f"user-{i}", email=f"user{i}@test.local", password_hash="unused") for i in (1, 2)
        ])
        self.session.add(Agent(slug="leader", backend_id="leader-backend", name="Leader",
                               enabled=True, internal_only=False, agent_config={}))
        self.session.add(chat_provider("initial", "selected"))
        self.session.commit()

    def use_offline_signing(self):
        """指定区域后 MinIO SDK 可以离线签名，无需查询桶区域。"""
        storage = get_storage()
        self.addCleanup(setattr, storage, "_client", storage._client)
        storage._client = Minio("localhost:9000", access_key="test", secret_key="test-secret", region="us-east-1")


class SQLiteModelTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        User.__table__.create(self.engine)
        ModelProvider.__table__.create(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)
        self.user_id = 1
        self.session.add_all([User(id=i, uid=f"u{i}", email=f"u{i}@test.local", password_hash="unused") for i in (1, 2)])
        self.session.commit()
        self.db = AsyncSessionAdapter(self.session)
        self.repository = ModelProviderRepository(self.db)

    async def asyncTearDown(self):
        self.session.close()
        self.engine.dispose()

    def defer_constraint_failure(self):
        """提交时才检查外键，使服务能先执行写入，再由数据库拒绝提交。"""
        connection = self.session.connection()
        connection.exec_driver_sql(
            "CREATE TABLE invalid_owner (user_id INTEGER REFERENCES user(id) DEFERRABLE INITIALLY DEFERRED)"
        )
        connection.exec_driver_sql("INSERT INTO invalid_owner VALUES (-1)")

    async def insert_provider(self, provider_id="local", **values):
        return await self.repository.create_model_provider(
            **{
                "provider_id": provider_id,
                "name": "Local",
                "base_url": "http://localhost:11434/v1",
                "protocol": "openai_compatible",
                "api_key": "secret-key",
                "extra_headers": {},
                "is_enabled": True,
                "enabled_models": [{"model_id": "qwen3:8b", "category": "chat", "capabilities": []}],
                **values,
            }
        )
