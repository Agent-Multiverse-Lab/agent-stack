"""为仓储和服务测试提供内存 SQLite 会话。"""

import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import ModelProvider, User
from backend.services.model_service.repository import ModelProviderRepository


class AsyncSessionAdapter:
    """使用同步 SQLite 执行 Repository 的异步接口。"""

    def __init__(self, session: Session):
        self.session = session

    def get_bind(self):
        return self.session.get_bind()

    def add(self, value) -> None:
        self.session.add(value)

    async def execute(self, statement, **kwargs):
        return self.session.execute(statement, **kwargs)

    async def flush(self) -> None:
        self.session.flush()

    async def get(self, model, key):
        return self.session.get(model, key)

    async def scalar(self, statement):
        return self.session.scalar(statement)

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
        self.db = AsyncMock(spec=AsyncSession)
        self.db.add.side_effect = self.session.add
        for name in ("execute", "flush", "commit", "rollback", "delete"):
            getattr(self.db, name).side_effect = getattr(self.session, name)
        self.repository = ModelProviderRepository(self.db)

    async def asyncTearDown(self):
        self.session.close()
        self.engine.dispose()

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
