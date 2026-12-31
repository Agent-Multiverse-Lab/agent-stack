"""离线验证 Alembic 版本链和不依赖现有表的 PostgreSQL DDL。"""

from io import StringIO

import yaml
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from backend.configs import config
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
