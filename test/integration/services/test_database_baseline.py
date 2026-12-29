"""在事务内的独立 PostgreSQL schema 上执行部署使用的 Alembic 命令。"""

import os
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from backend.infrastructure.database import Base
from backend.infrastructure.database.models import User, UserMemory
from backend.infrastructure.database.schema import require_schema_head, upgrade_schema
from test import PROJECT_ROOT


@pytest.fixture
def database():
    url = os.environ.get("AGENT_STACK_SCHEMA_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("需要独立的 PostgreSQL 测试库")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as db:
            schema = "baseline_" + uuid4().hex
            db.execute(sa.schema.CreateSchema(schema))
            db.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            yield db, Config(PROJECT_ROOT / "alembic.ini", attributes={"connection": db})
            # 外层事务由连接关闭时统一回滚，包括临时 schema。
    finally:
        engine.dispose()


def test_upgrade_from_empty_and_repeat_without_overwriting_data(database):
    db, settings = database
    with pytest.raises(RuntimeError, match="app-init"):
        require_schema_head(db)
    assert sa.inspect(db).get_table_names() == []

    upgrade_schema(db)
    require_schema_head(db)
    assert MigrationContext.configure(db).get_current_heads() == tuple(ScriptDirectory.from_config(settings).get_heads())
    assert set(sa.inspect(db).get_table_names()) == set(Base.metadata.tables) | {"alembic_version"}
    departments = "SELECT id, name, is_active FROM department"
    assert db.exec_driver_sql(departments).all() == [(1, "默认部门", True)]
    db.exec_driver_sql("UPDATE department SET name = '研发', is_active = false")
    db.execute(User.__table__.insert().values(uid="owner", email="owner@example.test", password_hash="unused"))
    db.execute(UserMemory.__table__.insert().values(uid="owner", enable_memory=False, content="保留", revision=2))

    # 与业务表共库的检查点归 LangGraph 管理。
    db.exec_driver_sql("CREATE TABLE checkpoints (id integer PRIMARY KEY)")
    upgrade_schema(db)
    command.check(settings)
    require_schema_head(db)
    assert db.exec_driver_sql(departments).all() == [(1, "研发", False)]
    assert db.exec_driver_sql("SELECT content, enable_memory FROM user_memory").all() == [("保留", False)]
    db.execute(User.__table__.delete())
    assert db.exec_driver_sql("SELECT count(*) FROM user_memory").scalar_one() == 0
    assert sa.inspect(db).has_table("checkpoints")


def test_previous_head_requires_explicit_switch_and_preserves_rows(database):
    db, settings = database
    command.upgrade(settings, "0001_initial")
    db.exec_driver_sql("UPDATE department SET name = '已有部门'")
    db.exec_driver_sql("UPDATE alembic_version SET version_num = '0079_capabilities'")
    with pytest.raises(RuntimeError, match="0079_capabilities"):
        require_schema_head(db)
    assert MigrationContext.configure(db).get_current_heads() == ("0079_capabilities",)

    command.stamp(settings, "0001_initial", purge=True)
    with pytest.raises(RuntimeError, match="初始基线不支持降级"):
        command.downgrade(settings, "base")
    assert MigrationContext.configure(db).get_current_heads() == ("0001_initial",)
    upgrade_schema(db)
    require_schema_head(db)
    assert db.exec_driver_sql("SELECT name FROM department").all() == [("已有部门",)]


def test_app_init_rejects_missing_table_even_at_head(database):
    db, _ = database
    upgrade_schema(db)
    db.exec_driver_sql("ALTER TABLE user_memory RENAME TO missing_user_memory")
    require_schema_head(db)
    with pytest.raises(RuntimeError, match="业务库缺少表 user_memory"):
        upgrade_schema(db)
    assert not sa.inspect(db).has_table("user_memory")
