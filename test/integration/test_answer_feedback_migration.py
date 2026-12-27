"""独立升级与回退保留原回答，物理删除回答时级联删除反馈。"""

from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from backend.infrastructure.database.models import AnswerFeedback


def test_answer_feedback_migration():
    migration = import_module("migrate.versions.0060_answer_feedback")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql("CREATE TABLE message (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO message VALUES (1), (2)")
        migration.upgrade()
        table = AnswerFeedback.__table__
        assert {c["name"] for c in inspect(conn).get_columns(table.name)} == set(table.columns.keys())
        assert inspect(conn).get_unique_constraints(table.name)[0]["column_names"] == ["message_id"]
        conn.execute(table.insert().values(message_id=1, rating="like", reason=""))
        migration.upgrade()  # 兼容应用已通过 create_all 创建表和索引的情况。
        assert conn.execute(table.select()).one().message_id == 1
        conn.exec_driver_sql("DELETE FROM message WHERE id=1")
        assert not conn.execute(table.select()).all()
        migration.downgrade()
        assert not inspect(conn).has_table(table.name)
        assert conn.exec_driver_sql("SELECT id FROM message").scalar_one() == 2
    engine.dispose()
