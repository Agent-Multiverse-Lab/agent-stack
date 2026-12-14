"""为每次测试建表复制模型定义，隔离不同数据库的 DDL 状态。"""

from sqlalchemy import MetaData, Table
from sqlalchemy.engine import Connection

from backend.database.base import Base


def create_test_tables(connection: Connection, *models: type[Base]) -> None:
    # PostgreSQL 用 ALTER TABLE 处理循环外键时会标记约束，复用它们会让 SQLite 漏建外键。
    metadata = MetaData()
    for model in models:
        table = model.__table__
        if not isinstance(table, Table):
            raise TypeError(f"{model.__name__} is not mapped to a table")
        table.to_metadata(metadata)
    metadata.create_all(connection)
