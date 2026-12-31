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


def test_agent_config_migration_preserves_frozen_values_and_execution_evidence(database):
    db, settings = database
    command.upgrade(settings, "0003_retire_agent_presets")
    db.exec_driver_sql("""
        INSERT INTO agent (slug, backend_id, name, description, agent_config, internal_only, enabled)
        VALUES ('a', 'LeaderAgent', 'A', '', '{"system_prompt":"role"}', false, true)
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_session (id, uid, thread_id, agent_id, title, config_snapshot, agent_session_metadata)
        VALUES (1, 'u', 't', 'a', 'A', '{"model_spec":"old:m","tools":["read"]}',
                '{"backend_id":"LeaderAgent","model_spec":"session:m","knowledge_base_ids":["kb"]}'),
               (2, 'u', 'empty', 'a', 'B', '{}', '{}'),
               (3, 'u', 'missing', 'a', 'C', NULL, '{}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_input (request_id, uid, thread_id, agent_id, content, message_type, msg_metadata, agent_request_config)
        VALUES ('i', 'u', 't', 'a', 'hello', 'text', '{}',
                '{"model_spec":"input:m","skills":[],"preload_skills":[],"source":"chat"}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_run (id, thread_id, agent_session_id, uid, agent_id, agent_status, run_metadata)
        VALUES ('r', 't', 1, 'u', 'a', 'completed',
                '{"model_spec":"stale:m","tool_approval_mode":"always_trust","context_snapshot":{"model_spec":"run:m","tools":[]},
                  "manifest":{"manifest_version":1},"manifest_fingerprint":"saved","source":"web"}'),
               ('v0', 't', 1, 'u', 'a', 'completed', '{"model_spec":"older:m","skill_snapshot":[{"slug":"report"}]}')
    """)
    upgrade_schema(db)
    command.check(settings)
    session, metadata = db.exec_driver_sql(
        "SELECT config_snapshot, agent_session_metadata FROM agent_session WHERE id=1"
    ).one()
    assert metadata == {"knowledge_base_ids": ["kb"]}
    assert session["model_spec"] == "session:m"
    assert session["backend_id"] == "LeaderAgent"
    assert session["tool_approval_mode"] == "default"
    assert db.exec_driver_sql(
        "SELECT config_snapshot->>'system_prompt' FROM agent_session WHERE id>1 ORDER BY id"
    ).scalars().all() == ["", "role"]
    queued = db.exec_driver_sql("SELECT agent_request_config FROM agent_input").scalar_one()
    assert queued == {"source": "chat", "config_snapshot": {**session, "model_spec": "input:m", "skills": []}}
    run = db.exec_driver_sql("SELECT run_metadata FROM agent_run WHERE id='r'").scalar_one()
    assert run == {
        "source": "web", "manifest": {"manifest_version": 1}, "manifest_fingerprint": "saved",
        "config_snapshot": {**session, "model_spec": "run:m", "tools": []},
    }
    older = db.exec_driver_sql("SELECT run_metadata FROM agent_run WHERE id='v0'").scalar_one()
    assert older["manifest"] == {"resources": {"skills": [{"slug": "report"}]}}
    assert "skill_snapshot" not in older and "manifest_fingerprint" not in older


def test_retiring_specialists_preserves_custom_configuration(database):
    db, settings = database
    command.upgrade(settings, "0002_agent_input")
    db.exec_driver_sql("""
        INSERT INTO agent (slug, backend_id, name, description, agent_config, internal_only, enabled)
        VALUES ('citation_agent', 'SubAgentGraph', '引用校验', '校验声明与所提供检索证据的对应关系',
                '{"system_prompt":"自定义提示词"}', true, true),
               ('image_processing_agent', 'SubAgentGraph', '图像处理', '通过 MCP 处理已有图像并返回产物引用',
                '{"mcps":["custom"]}', true, true)
    """)
    original = db.exec_driver_sql("SELECT * FROM agent ORDER BY slug").all()
    upgrade_schema(db)
    require_schema_head(db)
    assert db.exec_driver_sql("SELECT * FROM agent ORDER BY slug").all() == original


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


def test_input_upgrade_preserves_original_inputs_and_only_consumed_history(database):
    db, settings = database
    command.upgrade(settings, "0001_initial")
    db.exec_driver_sql("""
        INSERT INTO agent_session (id, uid, thread_id, agent_id, title, agent_session_metadata)
        VALUES (1, 'owner', 'thread', 'agent', 'conversation', '{}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_run (id, thread_id, agent_session_id, uid, agent_id, agent_status, trigger_message_id)
        VALUES ('run', 'thread', 1, 'owner', 'agent', 'completed', 5)
    """)
    for index, status in enumerate(("queued", "rejected", "cancelled", "failed", "dispatched"), 1):
        db.execute(sa.text("""
            INSERT INTO message (id, agent_session_id, agent_run_id, role, content, image_content, status, request_id, msg_metadata)
            VALUES (:id, 1, :run, 'user', :content, 'image', :message_status, :status, '{"source":"web"}')
        """), {
            "id": index, "content": status, "status": status, "run": "run" if index == 5 else None,
            "message_status": "completed" if index == 5 else status,
        })
        db.execute(sa.text("""
            INSERT INTO agent_run_request
              (request_id, uid, thread_id, agent_id, trigger_message_id, agent_request_config, status, dispatched_run_id)
            VALUES (:status, 'owner', 'thread', 'agent', :id, '{}', :status, :run)
        """), {"id": index, "status": status, "run": "run" if index == 5 else None})
    db.execute(User.__table__.insert().values(id=1, uid="owner", email="owner@example.test", password_hash="unused"))
    db.exec_driver_sql("""
        INSERT INTO attachment (id, user_id, file_id, file_name, content_type, file_size, object_name)
        VALUES (1, 1, 'a', 'a.txt', 'text/plain', 1, 'a'), (2, 1, 'b', 'b.txt', 'text/plain', 1, 'b')
    """)
    db.exec_driver_sql("INSERT INTO message_attachment (message_id, attachment_id, position) VALUES (1,1,1), (1,2,0), (5,1,0)")
    upgrade_schema(db)
    command.check(settings)
    assert db.exec_driver_sql("SELECT id, agent_run_id FROM message").all() == [(5, "run")]
    assert db.exec_driver_sql("SELECT message_id, attachment_id FROM message_attachment").all() == [(5, 1)]
    assert db.exec_driver_sql("SELECT count(*) FROM attachment").scalar_one() == 2
    assert db.exec_driver_sql("SELECT count(*) FROM agent_input WHERE request_id = content AND image_content = 'image'").scalar_one() == 5
    assert db.exec_driver_sql("SELECT msg_metadata FROM agent_input WHERE status='queued'").scalar_one() == {
        "source": "web", "attachment_file_ids": ["b", "a"],
    }
    assert db.exec_driver_sql("SELECT dispatched_run_id FROM agent_input WHERE status='dispatched'").scalar_one() == "run"
    assert db.exec_driver_sql("SELECT trigger_message_id FROM agent_run").scalar_one() == 5
