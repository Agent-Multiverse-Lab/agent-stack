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


def test_tool_migration_keeps_only_owned_results_and_declarations(database):
    db, settings = database
    command.upgrade(settings, "0004_agent_config_snapshot")
    db.exec_driver_sql("""
        INSERT INTO agent_session (id, uid, thread_id, agent_id, title, config_snapshot, agent_session_metadata)
        VALUES (1, 'u', 'one', 'a', 'A', '{}', '{}'), (2, 'v', 'two', 'a', 'B', '{}', '{}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_turn (id, agent_session_id, status, finished_at)
        VALUES ('a', 1, 'completed', now()), ('b', 2, 'completed', now()), ('later', 1, 'completed', now())
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_run (id, thread_id, agent_session_id, uid, agent_id, agent_status, turn_id, run_type, created_by_run_id)
        VALUES ('r1', 'one', 1, 'u', 'a', 'interrupted', 'a', 'chat', NULL),
               ('r2', 'two', 2, 'v', 'a', 'completed', 'b', 'chat', NULL),
               ('middle', 'one', 1, 'u', 'a', 'interrupted', 'a', 'resume', 'r1'),
               ('resume', 'one', 1, 'u', 'a', 'completed', 'a', 'resume', 'middle'),
               ('unrelated', 'one', 1, 'u', 'a', 'completed', 'a', 'resume', 'resume'),
               ('foreign', 'two', 2, 'v', 'a', 'completed', 'b', 'resume', 'r1'),
               ('later', 'one', 1, 'u', 'a', 'completed', 'later', 'resume', 'r1'),
               ('cyclic', 'one', 1, 'u', 'a', 'interrupted', 'a', 'resume', 'cyclic')
    """)
    db.exec_driver_sql("""
        INSERT INTO message (id, agent_session_id, agent_run_id, role, message_type, operation_id, content, msg_metadata, status)
        VALUES (1, 1, 'r1', 'assistant', 'text', 'same', 'sensitive',
                '{"tool_calls":[{"id":"same","name":"lookup","args":{"key":"trusted"},"index":0}]}', 'completed'),
               (2, 1, 'r1', 'tool', 'tool_audit', 'same', 'A',
                '{"tool_name":"lookup","output":{"content":"A"}}', 'completed'),
               (3, 2, 'r2', 'assistant', 'text', 'model', '',
                '{"tool_calls":[{"id":"same","name":"lookup","args":{}}]}', 'completed'),
               (4, 2, 'r2', 'tool', 'tool_audit', 'same', 'B', '{"tool_name":"lookup"}', 'completed'),
               (5, 1, 'resume', 'tool', 'tool_audit', 'approve', '', '{"output":"accepted"}', 'completed'),
               (6, 1, 'r1', 'ai', 'text', NULL, 'private', '{}', 'completed'),
               (7, 2, 'foreign', 'tool', 'tool_audit', 'approve', '', '{"source_model_message_id":1}', 'completed'),
               (8, 1, 'later', 'tool', 'tool_audit', 'approve', '', '{}', 'completed'),
               (9, 1, 'cyclic', 'tool', 'tool_audit', 'loop', '', '{}', 'completed'),
               (10, 1, 'cyclic', 'assistant', 'text', 'm2', '', '{"tool_calls":[{"id":"loop","name":"read"}]}', 'completed'),
               (11, 1, 'r1', 'tool', 'tool_audit', 'orphan', 'old', '{"output":null}', 'completed'),
               (12, 1, 'unrelated', 'tool', 'tool_audit', 'approve', '', '{}', 'completed'),
               (13, 1, 'r1', 'assistant', 'text', 'm3', '',
                '{"tool_calls":[{"id":"duplicate","name":"read"},{"id":"mismatch","name":"read"}]}', 'completed'),
               (14, 1, 'r1', 'assistant', 'text', 'm4', '', '{"tool_calls":[{"id":"duplicate","name":"read"}]}', 'completed'),
               (15, 1, 'r1', 'tool', 'tool_audit', 'duplicate', '', '{"tool_name":"read"}', 'completed'),
               (16, 1, 'r1', 'tool', 'tool_audit', 'mismatch', '', '{"tool_name":"write"}', 'completed'),
               (17, 1, 'r1', 'tool', 'tool_audit', 'legacy', '', '{"tool_call_id":"legacy","tool_name":"old"}', 'completed'),
               (18, 1, 'r1', 'tool', 'tool_audit', 'conflict', '', '{"tool_call_id":"other","tool_name":"old"}', 'completed'),
               (19, 1, 'r1', 'assistant', 'model_audit', 'same', '', '{}', 'completed')
    """)
    db.exec_driver_sql("""
        INSERT INTO tool_call (message_id, tool_call_id, tool_name, tool_arguments, tool_result, status)
        VALUES (1, 'same', 'lookup', '{}', 'overwritten', 'success'),
               (1, 'approve', 'execute', '{}', NULL, 'pending'),
               (1, 'approve', 'execute', '{}', 'unverified', 'success'),
               (6, NULL, 'hidden', '{}', 'unverified', 'success'),
               (6, 'legacy', 'old', '{"url":"local"}', 'unverified', 'success'),
               (6, 'conflict', 'old', '{}', 'unverified', 'success')
    """)

    upgrade_schema(db)
    command.check(settings)
    assert not sa.inspect(db).has_table("tool_call")
    messages = dict(db.exec_driver_sql("SELECT id, msg_metadata FROM message").all())
    assert set(messages) == set(range(1, 20))
    # 不同 Run 的同号工具、同 Run 的同号模型和历史用量记录都保留。
    assert db.exec_driver_sql("SELECT agent_run_id, role FROM message WHERE operation_id='same' ORDER BY id").all() == [
        ("r1", "assistant"), ("r1", "tool"), ("r2", "tool"), ("r1", "assistant"),
    ]
    assert messages[1]["tool_calls"] == [
        {"id": "same", "name": "lookup", "args": {"key": "trusted"}, "index": 0},
        {"id": "approve", "name": "execute", "args": {}},
    ]
    assert messages[6]["tool_calls"] == [
        {"id": None, "name": "hidden", "args": {}},
        {"id": "legacy", "name": "old", "args": {"url": "local"}},
        {"id": "conflict", "name": "old", "args": {}},
    ]
    assert "output" not in messages[17]
    assert "overwritten" not in str(messages) and "unverified" not in str(messages)
    assert messages[2]["output"] == {"content": "A"} and messages[4]["output"] == "B"
    assert messages[11]["output"] == "old"
    assert {key: row["source_model_message_id"] for key, row in messages.items() if "source_model_message_id" in row} == {
        2: 1, 4: 3, 5: 1, 17: 6,
    }
    assert messages[5]["source_model_operation_id"] == "same"
    assert messages[5]["output"] == "accepted"
    assert db.exec_driver_sql("SELECT DISTINCT content FROM message WHERE message_type='tool_audit'").all() == [("",)]
    with pytest.raises(RuntimeError, match="恢复迁移前备份"), db.begin_nested():
        command.downgrade(settings, "0004_agent_config_snapshot")
    require_schema_head(db)
    with pytest.raises(sa.exc.IntegrityError, match="ck_message_tool_output_only"), db.begin_nested():
        db.exec_driver_sql("UPDATE message SET content='duplicate' WHERE id=2")
    with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_declaration"), db.begin_nested():
        db.exec_driver_sql("UPDATE message SET operation_id='duplicate' WHERE id=11")


def test_tool_declaration_index_preserves_0005_audits_and_guards_downgrade(database):
    db, settings = database
    command.upgrade(settings, "0005_tool_execution")
    db.exec_driver_sql("""
        INSERT INTO agent_session (id, uid, thread_id, agent_id, title, config_snapshot, agent_session_metadata)
        VALUES (1, 'u', 't', 'a', 'A', '{}', '{}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_run (id, thread_id, agent_session_id, uid, agent_id, agent_status, run_type, created_by_run_id)
        VALUES ('first', 't', 1, 'u', 'a', 'interrupted', 'chat', NULL),
               ('next', 't', 1, 'u', 'a', 'completed', 'resume', 'first')
    """)
    db.exec_driver_sql("""
        INSERT INTO message (id, agent_session_id, agent_run_id, role, message_type, operation_id, content, msg_metadata, status)
        VALUES (1, 1, 'first', 'assistant', 'text', 'm1', '', '{"tool_calls":[{"id":"call_0","name":"read"}]}', 'completed'),
               (2, 1, 'next', 'tool', 'tool_audit', 'call_0', '',
                '{"source_model_message_id":1,"output":"rejected"}', 'completed'),
               (3, 1, 'next', 'assistant', 'text', 'm2', '', '{"tool_calls":[{"id":"call_0","name":"write"}]}', 'completed'),
               (4, 1, 'next', 'tool', 'tool_audit', 'legacy', '', '{"output":"unbound"}', 'completed')
    """)
    audits = "SELECT id, operation_id, msg_metadata FROM message WHERE role='tool' ORDER BY id"
    previous = db.exec_driver_sql(audits).all()
    upgrade_schema(db)
    command.check(settings)
    command.downgrade(settings, "0005_tool_execution")
    assert MigrationContext.configure(db).get_current_revision() == "0005_tool_execution"
    assert db.exec_driver_sql(audits).all() == previous
    upgrade_schema(db)
    assert db.exec_driver_sql(audits).all() == previous

    db.exec_driver_sql("""
        INSERT INTO message (id, agent_session_id, agent_run_id, role, message_type, operation_id, content, msg_metadata, status)
        VALUES (5, 1, 'next', 'tool', 'tool_audit', 'call_0', '', '{"source_model_message_id":3,"output":"done"}', 'completed')
    """)
    with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_declaration"), db.begin_nested():
        db.exec_driver_sql("""UPDATE message SET msg_metadata='{"source_model_message_id":1}' WHERE id=5""")
    with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_declaration"), db.begin_nested():
        db.exec_driver_sql("""UPDATE message SET operation_id='legacy', msg_metadata='{"source_model_message_id":null}' WHERE id=5""")
    with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_operation"), db.begin_nested():
        command.downgrade(settings, "0005_tool_execution")
    require_schema_head(db)
    command.check(settings)
    assert db.exec_driver_sql(audits).all() == [*previous, (5, "call_0", {"source_model_message_id": 3, "output": "done"})]


def test_duplicate_execution_stops_upgrade_before_retiring_table(database):
    db, settings = database
    command.upgrade(settings, "0004_agent_config_snapshot")
    db.exec_driver_sql("""
        INSERT INTO agent_session (id, uid, thread_id, agent_id, title, config_snapshot, agent_session_metadata)
        VALUES (1, 'u', 't', 'a', 'A', '{}', '{}')
    """)
    db.exec_driver_sql("""
        INSERT INTO agent_run (id, thread_id, agent_session_id, uid, agent_id, agent_status)
        VALUES ('r', 't', 1, 'u', 'a', 'completed')
    """)
    db.exec_driver_sql("""
        INSERT INTO message (agent_session_id, agent_run_id, role, message_type, operation_id, content, status)
        VALUES (1, 'r', 'tool', 'tool_audit', 'same', 'first', 'completed'),
               (1, 'r', 'tool', 'tool_audit', 'same', 'second', 'completed')
    """)
    with pytest.raises(sa.exc.IntegrityError, match="uq_message_run_tool_operation"), db.begin_nested():
        upgrade_schema(db)
    assert sa.inspect(db).has_table("tool_call")
    assert MigrationContext.configure(db).get_current_revision() == "0004_agent_config_snapshot"
    assert db.exec_driver_sql("SELECT content FROM message ORDER BY id").scalars().all() == ["first", "second"]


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
