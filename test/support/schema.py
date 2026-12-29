"""为每次测试建表复制模型定义，隔离不同数据库的 DDL 状态。"""

from contextlib import contextmanager

from sqlalchemy import MetaData, Table
from sqlalchemy.engine import Connection

from backend.infrastructure.database.base import Base
from backend.services.agent_service.models.cooperation_events import CooperationEvent
from backend.services.agent_service.models.cooperation_settings import CooperationSettings
from backend.services.agent_service.models.sessions import AgentSession
from backend.services.agent_service.models.turns import AgentTurn


def create_test_tables(connection: Connection, *models: type[Base]) -> None:
    """复制指定模型建表，未指定模型时复制完整测试库。"""
    # PostgreSQL 用 ALTER TABLE 处理循环外键时会标记约束，复用它们会让 SQLite 漏建外键。
    metadata = MetaData()
    # 轮次终态与状态事件在同一事务中写入。
    if AgentTurn in models and CooperationEvent not in models:
        models = (*models, CooperationEvent)
    if AgentSession in models and CooperationSettings not in models:
        models = (*models, CooperationSettings)
    tables = (model.__table__ for model in models) if models else Base.metadata.tables.values()
    for table in tables:
        if not isinstance(table, Table):
            raise TypeError(f"{table} is not a table")
        table.to_metadata(metadata)
    metadata.create_all(connection)


@contextmanager
def use_postgres_sessions(sessions):
    """让业务自行创建的短会话也连接当前测试的独立 schema。"""
    from backend.infrastructure.database import postgres_manager

    previous = postgres_manager.session_maker, postgres_manager.initialized
    postgres_manager.session_maker, postgres_manager.initialized = sessions, True
    try:
        yield
    finally:
        postgres_manager.session_maker, postgres_manager.initialized = previous
