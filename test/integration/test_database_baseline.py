"""离线验证 Alembic 版本链、PostgreSQL DDL 和 SQLite 约束。"""

from io import StringIO

import pytest
import sqlalchemy as sa
import yaml
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.configs import config
from backend.infrastructure.database.models import Message
from test import PROJECT_ROOT


def test_compose_waits_for_successful_app_init():
    services = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text())["services"]
    init = services["app-init"]
    assert init["command"][-2:] == ["-m", "backend.bootstrap.app"]
    assert init["restart"] == "no"
    assert init["depends_on"]["postgres"]["condition"] == "service_healthy"
    for name in ("api", "agent-worker", "task-worker", "sandbox-service"):
        service = services[name]
        assert service["depends_on"]["app-init"]["condition"] == "service_completed_successfully"
        assert service["image"] == init["image"]
        assert service["environment"]["DATABASE_URL"] == init["environment"]["DATABASE_URL"]


def test_single_chain_and_offline_baseline(monkeypatch):
    monkeypatch.setattr(config, "database_url", "postgresql+asyncpg://localhost/offline")
    output = StringIO()
    settings = Config(PROJECT_ROOT / "alembic.ini", output_buffer=output)
    scripts = ScriptDirectory.from_config(settings)
    assert scripts.get_bases() == ["0001_initial"]
    assert len(scripts.get_heads()) == 1

    command.upgrade(settings, "0001_initial", sql=True)
    ddl = output.getvalue()
    assert 'CREATE TABLE "user"' in ddl
    assert 'CHECK ("fetch" IN' in ddl
    assert "CREATE INDEX ix_agent_run_lease ON agent_run (agent_status, lease_expires_at)" in ddl
    assert "CREATE UNIQUE INDEX uq_agent_turn_one_open_per_session" in ddl
    assert ddl.index("CREATE TABLE agent_run (") < ddl.index("ADD CONSTRAINT fk_agent_turn_current_run")
    assert ddl.index("CREATE TABLE message (") < ddl.index("ADD CONSTRAINT agent_run_output_message_id_fkey")
    assert "INSERT INTO department (name) VALUES ('默认部门')" in ddl
    assert "DROP TABLE" not in ddl


def test_tool_execution_migration_offline_sql(monkeypatch):
    monkeypatch.setattr(config, "database_url", "postgresql+asyncpg://localhost/offline")
    output = StringIO()
    settings = Config(PROJECT_ROOT / "alembic.ini", output_buffer=output)
    command.upgrade(settings, "0004_agent_config_snapshot:0005_tool_execution", sql=True)
    sql = output.getvalue()
    assert "ON message (agent_run_id, operation_id) WHERE role = 'tool' AND operation_id IS NOT NULL" in sql
    assert sql.index("CREATE UNIQUE INDEX uq_message_run_tool_operation") < sql.index("DROP TABLE tool_call")
    assert "ck_message_tool_output_only" in sql


def test_tool_declaration_migration_offline_sql(monkeypatch):
    monkeypatch.setattr(config, "database_url", "postgresql+asyncpg://localhost/offline")
    output = StringIO()
    settings = Config(PROJECT_ROOT / "alembic.ini", output_buffer=output)
    command.upgrade(settings, "0005_tool_execution:0006_tool_declaration", sql=True)
    sql = output.getvalue()
    assert sql.index("CREATE UNIQUE INDEX uq_message_run_tool_declaration") < sql.index("DROP INDEX uq_message_run_tool_operation")
    assert "COALESCE(msg_metadata ->> 'source_model_message_id', '0')" in sql
    assert "WHERE role = 'tool' AND operation_id IS NOT NULL" in sql
    assert "UPDATE message" not in sql and "DELETE FROM message" not in sql


def test_sqlite_tool_execution_is_unique_per_declaration():
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as db:
            table = Message.__table__
            table.create(db)
            insert = table.insert().values(agent_session_id=1, agent_run_id="resume", operation_id="call_0")
            model = insert.values(role="assistant", message_type="model_audit")
            db.execute(model)
            db.execute(model)
            tool = insert.values(role="tool", message_type="tool_audit")
            db.execute(tool, [
                {"msg_metadata": {"source_model_message_id": 1}},
                {"msg_metadata": {"source_model_message_id": 2}},
                {"msg_metadata": {}},
            ])
            for source in (1, None):
                with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_declaration"), db.begin_nested():
                    db.execute(tool.values(msg_metadata={"source_model_message_id": source}))
    finally:
        engine.dispose()
