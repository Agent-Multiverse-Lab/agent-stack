"""回执迁移应与 ORM 映射一致并能单独撤销。"""

from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from backend.services.agent_service.models.inputs import AgentInputReceipt


def test_receipt_migration_round_trip():
    migration = import_module("migrate.versions.0047_agent_input_receipt")
    engine = create_engine("sqlite://")
    table = AgentInputReceipt.__table__
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        columns = inspect(conn).get_columns(table.name)
        assert {item["name"]: item["nullable"] for item in columns} == {col.name: col.nullable for col in table.columns}
        unique, = inspect(conn).get_unique_constraints(table.name)
        assert unique["column_names"] == ["uid", "thread_id", "idempotency_key"]
        migration.downgrade()
        assert not inspect(conn).has_table(table.name)
    engine.dispose()
