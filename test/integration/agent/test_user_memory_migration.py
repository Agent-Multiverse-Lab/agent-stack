"""已有账号升级后不生成空行，降级前必须处理已保存的内容与关闭选择。"""

from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from backend.infrastructure.database.models import UserMemory


def test_memory_migration():
    migration = import_module("migrate.versions.0078_user_memory")
    assert migration.down_revision == "0061_parity_merge"
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql('CREATE TABLE "user" (uid VARCHAR PRIMARY KEY)')
        conn.exec_driver_sql("""INSERT INTO "user" VALUES ('alice'), ('bob')""")
        migration.upgrade()
        table = UserMemory.__table__
        assert {c["name"] for c in inspect(conn).get_columns(table.name)} == set(table.columns.keys())
        assert not conn.execute(table.select()).all()
        conn.execute(table.insert().values(uid="alice", enable_memory=False, content="", revision=2))
        migration.upgrade()
        with pytest.raises(RuntimeError, match="备份"):
            migration.downgrade()
        assert conn.execute(table.select()).one().enable_memory is False
        conn.exec_driver_sql("""DELETE FROM "user" WHERE uid = 'alice'""")
        assert not conn.execute(table.select()).all()
        migration.downgrade()
        assert not inspect(conn).has_table(table.name)
        assert conn.exec_driver_sql('SELECT uid FROM "user"').scalar_one() == "bob"
    engine.dispose()
