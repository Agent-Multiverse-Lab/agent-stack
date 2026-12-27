"""执行记录的结构、外键及迁移验证。"""

import importlib.util
import io
import os
import unittest
import uuid
from datetime import UTC, datetime, timedelta
from importlib import import_module
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers

from backend.infrastructure.database import AgentRunExecution, AgentTurn
from backend.infrastructure.database.models import AgentRun, AgentSession, Message, Project, User
from test import PROJECT_ROOT
from test.support.schema import create_test_tables

POSTGRES_URL = os.environ.get("AGENT_STACK_SCHEMA_TEST_POSTGRES_URL")
MIGRATION_PATH = (
    PROJECT_ROOT / "migrate/versions/0017_agent_run_attempt.py"
)
spec = importlib.util.spec_from_file_location("agent_run_attempt_migration", MIGRATION_PATH)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


class DatabaseTestCase(unittest.TestCase):
    database_url = "sqlite://"
    foreign_keys = True

    def setUp(self):
        self.engine = sa.create_engine(self.database_url)
        self.db = self.engine.connect()
        self.transaction = self.db.begin()
        if self.db.dialect.name == "postgresql":
            # 每个测试的表都在一次可回滚事务的独立 schema 中，绝不修改业务表。
            schema = "attempt_test_" + uuid.uuid4().hex
            self.db.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            self.db.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        elif self.foreign_keys:
            self.db.exec_driver_sql("PRAGMA foreign_keys=ON")

    def tearDown(self):
        self.transaction.rollback()
        self.db.close()
        self.engine.dispose()

    def assert_integrity_error(self, statement):
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(statement)


class RunExecutionSchemaTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        configure_mappers()
        create_test_tables(self.db, User, Project, AgentSession, AgentTurn, Message, AgentRun, AgentRunExecution)
        self.run = AgentRun.__table__
        self.execution = AgentRunExecution.__table__
        self.db.execute(User.__table__.insert().values(
            uid="user-1", email="user@example.test", password_hash="unused",
        ))
        self.db.execute(AgentSession.__table__.insert().values(
            id=1, uid="user-1", thread_id="thread-1", agent_id="agent", title="test",
        ))
        self.db.execute(self.run.insert(), [
            {"id": run_id, "uid": "user-1", "agent_session_id": 1,
             "thread_id": f"thread-{run_id}", "agent_id": "agent", "agent_status": "running"}
            for run_id in ("run-1", "run-2")
        ])

    def insert_execution(self, execution_id="execution-1", run_id="run-1", execution_no=1, **changes):
        self.db.execute(self.execution.insert().values(
            id=execution_id, run_id=run_id, execution_no=execution_no, worker_id="worker-1", status="running", **changes,
        ))

    def test_turn_stays_exclusive_while_waiting_and_cancelling_then_keeps_history(self):
        turns = AgentTurn.__table__
        self.db.execute(turns.insert().values(agent_session_id=1))
        current = self.db.execute(sa.select(turns)).one()
        self.assertEqual(current.status, "running")
        for status in ("running", "waiting", "cancel_requested"):
            self.db.execute(turns.update().where(turns.c.id == current.id).values(status=status))
            self.assert_integrity_error(turns.insert().values(agent_session_id=1))
        self.db.execute(turns.update().values(status="cancelled", finished_at=sa.func.now()))
        self.db.execute(turns.insert().values(agent_session_id=1))
        self.assertCountEqual(self.db.scalars(sa.select(turns.c.status)), ["running", "cancelled"])

    def test_turn_validates_session_status_and_completion_time(self):
        insert = AgentTurn.__table__.insert()
        now = datetime.now(UTC)
        self.assert_integrity_error(insert.values(agent_session_id=999))
        for status in ("completed", "failed", "cancelled"):
            self.assert_integrity_error(insert.values(agent_session_id=1, status=status))
            self.db.execute(insert.values(agent_session_id=1, status=status, created_at=now, finished_at=now))
        for status in ("running", "waiting", "cancel_requested", "unknown"):
            self.assert_integrity_error(insert.values(agent_session_id=1, status=status, created_at=now, finished_at=now))
        self.assert_integrity_error(insert.values(
            agent_session_id=1, status="completed", created_at=now, finished_at=now - timedelta(seconds=1),
        ))

    def test_delegated_run_and_resume_stay_in_their_own_session(self):
        self.db.execute(AgentSession.__table__.insert().values(
            id=2, uid="user-1", thread_id="thread-2", agent_id="agent", title="delegated",
        ))
        turns = AgentTurn.__table__
        self.db.execute(turns.insert().values(id="turn-1", agent_session_id=1))
        self.db.execute(turns.insert().values(
            id="turn-2", agent_session_id=2, status="waiting",
        ))
        self.db.execute(self.run.update().where(self.run.c.id == "run-1").values(
            turn_id="turn-1", thread_id="thread-1",
        ))
        child = self.run.update().where(self.run.c.id == "run-2").values(
            thread_id="thread-2", agent_session_id=2, agent_status="interrupted", run_type="subagent",
            created_by_run_id="run-1",
        )
        self.assert_integrity_error(child.values(turn_id="turn-1"))
        self.db.execute(child.values(turn_id="turn-2"))
        self.db.execute(turns.update().where(turns.c.id == "turn-2").values(status="running"))
        self.db.execute(self.run.insert().values(
            id="answer", uid="user-1", agent_id="agent", thread_id="thread-2", agent_session_id=2,
            turn_id="turn-2", run_type="resume", created_by_run_id="run-2", agent_status="running",
        ))
        runs = sa.select(self.run.c.id, self.run.c.created_by_run_id).where(self.run.c.turn_id == "turn-2")
        self.assertCountEqual(self.db.execute(runs).all(), [("run-2", "run-1"), ("answer", "run-2")])

    def test_old_run_insert_leaves_worker_null_and_no_history(self):
        self.assertNotIn("current_attempt_id", self.run.c)
        self.assertNotIn("owner_worker_id", self.run.c)
        self.assertEqual(self.db.execute(sa.select(self.run.c.worker_id)).all(), [(None,), (None,)])
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(self.execution)), 0)

    def test_execution_numbers_are_unique_within_each_run(self):
        self.insert_execution()
        self.assert_integrity_error(self.execution.insert().values(
            id="duplicate", run_id="run-1", execution_no=1, worker_id="worker-1", status="running",
        ))
        # 同一 Run 只允许一条开放 execution；先结束第一条，再创建下一条。
        self.db.execute(self.execution.update().where(
            self.execution.c.id == "execution-1"
        ).values(finished_at=datetime.now(UTC), status="completed"))
        self.insert_execution("execution-2", execution_no=2)
        self.insert_execution("execution-3", run_id="run-2")
        rows = self.db.execute(sa.select(self.execution).order_by(self.execution.c.id)).mappings().all()
        self.assertEqual([row["execution_no"] for row in rows], [1, 2, 1])
        self.assertEqual({row["worker_id"] for row in rows}, {"worker-1"})
        self.assertTrue(all(row["started_at"] is not None for row in rows))

    def test_only_one_open_execution_per_run(self):
        self.insert_execution()
        self.assert_integrity_error(self.execution.insert().values(
            id="second-open", run_id="run-1", execution_no=2,
            worker_id="worker-2", status="running",
        ))

    def test_only_one_executing_run_per_thread(self):
        self.assert_integrity_error(self.run.insert().values(
            id="run-dup", uid="user-1", agent_session_id=1,
            thread_id="thread-run-1", agent_id="agent", agent_status="pending",
        ))
        self.db.execute(self.run.insert().values(
            id="run-completed", uid="user-1", agent_session_id=1,
            thread_id="thread-run-1", agent_id="agent", agent_status="completed",
        ))
        self.db.execute(self.run.insert().values(
            id="run-interrupted", uid="user-1", agent_session_id=1,
            thread_id="thread-run-1", agent_id="agent", agent_status="interrupted",
        ))

    def test_execution_requires_existing_run_and_required_fields(self):
        self.assert_integrity_error(self.execution.insert().values(
            id="orphan", run_id="missing", execution_no=1, worker_id="worker-1", status="running",
        ))
        for field in ("run_id", "execution_no", "worker_id", "status", "started_at"):
            values = dict(id="invalid", run_id="run-1", execution_no=1, worker_id="worker-1", status="running")
            values[field] = None
            with self.subTest(field=field):
                self.assert_integrity_error(self.execution.insert().values(**values))

    def test_execution_can_be_deleted_without_updating_run(self):
        self.insert_execution()
        self.db.execute(self.execution.delete().where(self.execution.c.id == "execution-1"))
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(self.run)), 2)

    def test_run_delete_cascades_own_history(self):
        self.insert_execution()
        self.insert_execution("execution-2", "run-2")
        self.db.execute(self.run.delete().where(self.run.c.id == "run-1"))
        self.assertEqual(self.db.execute(sa.select(self.execution.c.id)).scalars().all(), ["execution-2"])
        self.db.execute(AgentSession.__table__.delete().where(AgentSession.__table__.c.id == 1))
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(self.execution)), 0)


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresRunExecutionSchemaTest(RunExecutionSchemaTest):
    database_url = POSTGRES_URL


class AgentSessionMigrationTest(DatabaseTestCase):
    def test_rename_roundtrip_keeps_session_history_and_delegation_constraints(self):
        # 独立构造旧表，避免用新版 ORM 生成的表反推旧库，漏掉历史字段。
        sql = self.db.exec_driver_sql
        pk = "SERIAL" if self.db.dialect.name == "postgresql" else "INTEGER"
        sql(f"CREATE TABLE conversation (id {pk} PRIMARY KEY, thread_id TEXT UNIQUE, conversation_metadata TEXT)")
        sql("INSERT INTO conversation (thread_id, conversation_metadata) VALUES ('a', 'config-a'), ('b', 'config-b')")
        for table in ("message", "agent_run"):
            sql(f"CREATE TABLE {table} (conversation_id INTEGER REFERENCES conversation(id) ON DELETE CASCADE)")
            sql(f"INSERT INTO {table} VALUES (2)")
        sql(
            "CREATE TABLE subagent_conversation_relation ("
            "parent_conversation_id INTEGER REFERENCES conversation(id), "
            "child_conversation_id INTEGER REFERENCES conversation(id), deleted_at TEXT, "
            "CONSTRAINT ck_subagent_conversation_relation_not_self CHECK (parent_conversation_id <> child_conversation_id))"
        )
        sql(
            "CREATE UNIQUE INDEX uq_subagent_conversation_relation_active_child "
            "ON subagent_conversation_relation (child_conversation_id) WHERE deleted_at IS NULL"
        )
        sql("INSERT INTO subagent_conversation_relation VALUES (1, 2, 'archived'), (1, 2, NULL)")

        revision = import_module("migrate.versions.0039_agent_session")
        with patch.object(revision, "op", Operations(MigrationContext.configure(self.db))):
            revision.upgrade()
            self.assertEqual(
                sql("SELECT thread_id, agent_session_metadata FROM agent_session WHERE id=2").one(),
                ("b", "config-b"),
            )
            self.assertEqual(sql(
                "SELECT parent_agent_session_id, child_agent_session_id FROM subagent_session_relation "
                "WHERE deleted_at IS NULL"
            ).one(), (1, 2))
            for table in ("message", "agent_run"):
                self.assertEqual(sql(f"SELECT agent_session_id FROM {table}").scalar_one(), 2)
                self.assert_integrity_error(sa.text(f"INSERT INTO {table} VALUES (99)"))
            self.assert_integrity_error(sa.text("INSERT INTO subagent_session_relation VALUES (1, 1, NULL)"))
            self.assert_integrity_error(sa.text("INSERT INTO subagent_session_relation VALUES (1, 2, NULL)"))
            sql("INSERT INTO agent_session (thread_id) VALUES ('c')")
            revision.downgrade()
            self.assertEqual(sql("SELECT id FROM conversation WHERE thread_id='c'").scalar_one(), 3)
            self.assertEqual(sql("SELECT conversation_metadata FROM conversation WHERE id=2").scalar_one(), "config-b")
            self.assertEqual(sql("SELECT count(*) FROM subagent_conversation_relation").scalar_one(), 2)
            for table in ("message", "agent_run"):
                self.assertEqual(sql(f"SELECT conversation_id FROM {table}").scalar_one(), 2)


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresAgentSessionMigrationTest(AgentSessionMigrationTest):
    database_url = POSTGRES_URL


class AgentTurnMigrationTest(DatabaseTestCase):
    def test_turn_pointers_follow_resume_chain_and_keep_missing_results_empty(self):
        sql = self.db.exec_driver_sql
        sql("CREATE TABLE agent_turn (id VARCHAR(64) PRIMARY KEY, status VARCHAR(32))")
        sql("CREATE TABLE agent_run (id VARCHAR(64) PRIMARY KEY, turn_id VARCHAR(64), run_type VARCHAR(32), "
            "created_by_run_id VARCHAR(64), created_at INTEGER, agent_session_id INTEGER, "
            "agent_status VARCHAR(32), output_message_id INTEGER)")
        sql("CREATE TABLE message (id INTEGER PRIMARY KEY, agent_run_id VARCHAR(64), "
            "agent_session_id INTEGER, role VARCHAR(16))")
        sql("INSERT INTO agent_turn VALUES ('t1', 'completed'), ('t2', 'waiting'), ('t3', 'completed')")
        sql("INSERT INTO agent_run VALUES "
            "('z', 't1', 'chat', NULL, 1, 1, 'interrupted', NULL), "
            "('a', 't1', 'resume', 'z', 1, 1, 'completed', 1), "
            "('b', 't2', 'chat', NULL, 1, 2, 'interrupted', NULL), "
            "('c', 't3', 'chat', NULL, 1, 3, 'completed', NULL)")
        sql("INSERT INTO message VALUES (1, 'a', 1, 'assistant')")
        revision = import_module("migrate.versions.0046_turn_lifecycle")
        with patch.object(revision, "op", Operations(MigrationContext.configure(self.db))):
            revision.upgrade()
            self.assertEqual(
                sql("SELECT id, current_run_id, result_run_id FROM agent_turn ORDER BY id").all(),
                [("t1", "a", "a"), ("t2", "b", None), ("t3", "c", None)],
            )
            self.assertEqual(sql("SELECT count(waitpoint) FROM agent_turn WHERE id='t2'").scalar_one(), 1)
            if self.db.dialect.name == "postgresql":
                sql("SET CONSTRAINTS ALL IMMEDIATE")
                self.assert_integrity_error(sa.text("UPDATE agent_turn SET current_run_id='c' WHERE id='t2'"))
            revision.downgrade()
        self.assertEqual({c["name"] for c in sa.inspect(self.db).get_columns("agent_turn")}, {"id", "status"})
        self.assertEqual(sql("SELECT count(*) FROM agent_run").scalar_one(), 4)

    def test_removing_turn_parent_keeps_sessions_runs_and_live_turn_constraints(self):
        sql = self.db.exec_driver_sql
        sql("CREATE TABLE agent_session (id INTEGER PRIMARY KEY)")
        sql("CREATE TABLE agent_run (id VARCHAR(64) PRIMARY KEY, agent_status VARCHAR(32) NOT NULL, "
            "agent_session_id INTEGER NOT NULL REFERENCES agent_session(id), created_by_run_id VARCHAR(64))")
        sql("INSERT INTO agent_session VALUES (1), (2)")
        ops = Operations(MigrationContext.configure(self.db))
        previous = import_module("migrate.versions.0040_agent_turn")
        with patch.object(previous, "op", ops):
            previous.upgrade()
        sql("CREATE TABLE subagent_session_relation (parent_agent_session_id INTEGER REFERENCES agent_session(id), "
            "child_agent_session_id INTEGER REFERENCES agent_session(id), created_by_run_id VARCHAR(64) REFERENCES agent_run(id))")
        sql("INSERT INTO agent_turn (id, agent_session_id, parent_turn_id, status) "
            "VALUES ('a', 1, NULL, 'running'), ('b', 2, 'a', 'waiting')")
        sql("INSERT INTO agent_run (id, agent_status, agent_session_id, created_by_run_id, turn_id) "
            "VALUES ('r1', 'running', 1, NULL, 'a'), ('r2', 'interrupted', 2, 'r1', 'b')")
        sql("INSERT INTO subagent_session_relation VALUES (1, 2, 'r1')")

        def snapshot():
            return (
                sql("SELECT id, agent_session_id, status, created_at, finished_at FROM agent_turn ORDER BY id").all(),
                sql("SELECT * FROM agent_run ORDER BY id").all(),
                sql("SELECT * FROM subagent_session_relation").all(),
            )

        before = snapshot()
        revision = import_module("migrate.versions.0041_drop_turn_parent")
        with patch.object(revision, "op", ops):
            revision.upgrade()
            self.assertEqual({c["name"] for c in sa.inspect(self.db).get_columns("agent_turn")},
                             {"id", "agent_session_id", "status", "created_at", "finished_at"})
            self.assertEqual(snapshot(), before)
            self.assert_integrity_error(sa.text("INSERT INTO agent_turn (id, agent_session_id) VALUES ('dup', 2)"))
            self.assert_integrity_error(sa.text("UPDATE agent_run SET turn_id='a' WHERE id='r2'"))
            revision.downgrade()
            self.assertEqual(snapshot(), before)
            self.assertEqual(sql("SELECT count(parent_turn_id) FROM agent_turn").scalar_one(), 0)
            self.assert_integrity_error(sa.text("UPDATE agent_turn SET parent_turn_id=id"))

    def test_upgrade_and_rollback_keep_existing_runs_and_execution_history(self):
        sql = self.db.exec_driver_sql
        sql("CREATE TABLE agent_session (id INTEGER PRIMARY KEY)")
        sql("CREATE TABLE agent_run (id VARCHAR(64) PRIMARY KEY, agent_status VARCHAR(32) NOT NULL, "
            "agent_session_id INTEGER NOT NULL REFERENCES agent_session(id))")
        sql("CREATE TABLE agent_run_execution (run_id VARCHAR(64) REFERENCES agent_run(id) ON DELETE CASCADE)")
        sql("CREATE TABLE message (agent_run_id VARCHAR(64) REFERENCES agent_run(id) ON DELETE SET NULL)")
        sql("INSERT INTO agent_session VALUES (1), (2)")
        sql("INSERT INTO agent_run VALUES ('old', 'completed', 1)")
        sql("INSERT INTO agent_run_execution VALUES ('old')")
        sql("INSERT INTO message VALUES ('old')")
        revision = import_module("migrate.versions.0040_agent_turn")
        with patch.object(revision, "op", Operations(MigrationContext.configure(self.db))):
            revision.upgrade()
            self.assertIsNone(sql("SELECT turn_id FROM agent_run WHERE id='old'").scalar_one())
            sql("INSERT INTO agent_turn (id, agent_session_id, status) VALUES ('t1', 1, 'waiting')")
            self.assert_integrity_error(sa.text("INSERT INTO agent_turn (id, agent_session_id) VALUES ('t2', 1)"))
            self.assert_integrity_error(sa.text("UPDATE agent_turn SET status='completed'"))
            self.assert_integrity_error(sa.text("UPDATE agent_run SET turn_id='missing'"))
            sql("INSERT INTO agent_turn (id, agent_session_id, parent_turn_id) VALUES ('child', 2, 't1')")
            self.assert_integrity_error(sa.text("UPDATE agent_run SET turn_id='child'"))
            sql("UPDATE agent_turn SET status='completed', finished_at=CURRENT_TIMESTAMP WHERE id='t1'")
            sql("INSERT INTO agent_turn (id, agent_session_id) VALUES ('t2', 1)")
            sql("INSERT INTO agent_run (id, agent_status, agent_session_id, turn_id) VALUES ('new', 'running', 1, 't2')")
            revision.downgrade()
        self.assertNotIn("agent_turn", sa.inspect(self.db).get_table_names())
        self.assertEqual(sql("SELECT * FROM agent_run ORDER BY id").all(), [("new", "running", 1), ("old", "completed", 1)])
        self.assertEqual(sql("SELECT run_id FROM agent_run_execution").scalar_one(), "old")
        self.assertEqual(sql("SELECT agent_run_id FROM message").scalar_one(), "old")
        self.assert_integrity_error(sa.text("INSERT INTO agent_run_execution VALUES ('missing')"))


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresAgentTurnMigrationTest(AgentTurnMigrationTest):
    database_url = POSTGRES_URL


class RunAttemptMigrationTest(DatabaseTestCase):
    # SQLite batch ALTER 重建表；迁移结构比较使用默认的 FK OFF，完整外键行为见上方测试。
    foreign_keys = False

    def setUp(self):
        super().setUp()
        self.legacy = sa.Table(
            "agent_run", sa.MetaData(),
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("agent_status", sa.String(32), nullable=False),
            sa.Column("request_id", sa.String(128), unique=True),
            sa.Column("error", sa.Text()),
            sa.Column("run_metadata", sa.JSON(), nullable=False),
            sa.Index("ix_legacy_status", "agent_status"),
        )
        self.legacy.create(self.db)
        self.rows = [
            {"id": f"run-{i}", "agent_status": status, "request_id": f"request-{i}",
             "error": "existing error" if status == "failed" else None,
             "run_metadata": {"model": "existing-model", "value": i}}
            for i, status in enumerate((
                "pending", "queued", "running", "cancel_requested",
                "completed", "failed", "cancelled", "interrupted",
            ))
        ]
        self.db.execute(self.legacy.insert(), self.rows)
        self.operations = Operations(MigrationContext.configure(self.db))

    def migrate(self, direction="upgrade"):
        with patch.object(migration, "op", self.operations):
            getattr(migration, direction)()

    def assert_legacy_unchanged(self):
        self.assertEqual(
            self.db.execute(sa.select(self.legacy).order_by(self.legacy.c.id)).mappings().all(),
            self.rows,
        )
        inspector = sa.inspect(self.db)
        self.assertIn("ix_legacy_status", {item["name"] for item in inspector.get_indexes("agent_run")})
        self.assertIn(["request_id"], [item["column_names"] for item in inspector.get_unique_constraints("agent_run")])

    def test_upgrade_preserves_rows_and_matches_attempt_model(self):
        self.migrate()
        self.assert_legacy_unchanged()
        inspector = sa.inspect(self.db)
        columns = {item["name"]: item for item in inspector.get_columns("agent_run_attempt")}
        self.assertEqual(
            set(columns),
            set(AgentRunExecution.__table__.c.keys())
            - {"execution_no", "heartbeat_at", "lease_expires_at"},
        )
        for column in AgentRunExecution.__table__.c:
            if column.name in {"execution_no", "heartbeat_at", "lease_expires_at"}:
                continue
            with self.subTest(column=column.name):
                self.assertEqual(columns[column.name]["nullable"], column.nullable)
                self.assertEqual(
                    str(columns[column.name]["type"].compile(dialect=self.db.dialect)),
                    str(column.type.compile(dialect=self.db.dialect)),
                )
        self.assertIsNotNone(columns["started_at"]["default"])
        current_fk = next(
            item for item in inspector.get_foreign_keys("agent_run")
            if item["name"] == "fk_agent_run_current_attempt"
        )
        self.assertEqual(current_fk["constrained_columns"], ["id", "current_attempt_id"])
        self.assertEqual(current_fk["referred_columns"], ["run_id", "id"])
        self.assertEqual(current_fk["referred_table"], "agent_run_attempt")
        attempt_fk = inspector.get_foreign_keys("agent_run_attempt")[0]
        self.assertEqual(attempt_fk["options"].get("ondelete"), "CASCADE")
        self.assertIn(["run_id", "id"], [
            item["column_names"] for item in inspector.get_unique_constraints("agent_run_attempt")
        ])
        indexes = {item["name"]: item for item in inspector.get_indexes("agent_run_attempt")}
        self.assertEqual(indexes["ix_agent_run_attempt_run_started"]["column_names"], ["run_id", "started_at"])
        rows = self.db.execute(sa.text("SELECT current_attempt_id, owner_worker_id FROM agent_run")).all()
        self.assertEqual(rows, [(None, None)] * len(self.rows))
        self.assertEqual(self.db.scalar(sa.text("SELECT COUNT(*) FROM agent_run_attempt")), 0)

    def test_downgrade_with_current_attempt_preserves_legacy_data(self):
        self.migrate()
        legacy_attempt = sa.Table("agent_run_attempt", sa.MetaData(), autoload_with=self.db)
        self.db.execute(legacy_attempt.insert().values(
            id="attempt-1", run_id="run-0", worker_id="worker-1", status="running",
        ))
        self.db.execute(sa.text(
            "UPDATE agent_run SET current_attempt_id='attempt-1', owner_worker_id='worker-1' "
            "WHERE id='run-0'"
        ))
        self.migrate("downgrade")
        self.assert_legacy_unchanged()
        inspector = sa.inspect(self.db)
        self.assertNotIn("agent_run_attempt", inspector.get_table_names())
        self.assertEqual({c["name"] for c in inspector.get_columns("agent_run")}, set(self.legacy.c.keys()))
        self.migrate()
        self.assert_legacy_unchanged()

    def test_existing_style_insert_still_works_after_upgrade(self):
        self.migrate()
        self.db.execute(self.legacy.insert().values(
            id="new-run", agent_status="pending", request_id="new-request", run_metadata={},
        ))
        self.assertEqual(self.db.execute(sa.text(
            "SELECT current_attempt_id, owner_worker_id FROM agent_run WHERE id='new-run'"
        )).one(), (None, None))


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresRunAttemptMigrationTest(RunAttemptMigrationTest):
    database_url = POSTGRES_URL


class RunAttemptPostgresDDLTest(unittest.TestCase):
    def test_offline_upgrade_and_downgrade_break_fk_cycle_in_order(self):
        buffer = io.StringIO()
        operations = Operations(MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer},
        ))
        with patch.object(migration, "op", operations):
            migration.upgrade()
            migration.downgrade()
        sql = buffer.getvalue()
        self.assertLess(sql.index("CREATE TABLE agent_run_attempt"), sql.index("ADD CONSTRAINT fk_agent_run_current_attempt"))
        self.assertLess(sql.index("DROP CONSTRAINT fk_agent_run_current_attempt"), sql.index("DROP TABLE agent_run_attempt"))
        self.assertIn("TIMESTAMP WITH TIME ZONE", sql)
        self.assertNotIn("UPDATE ", sql)
        self.assertNotIn("INSERT INTO ", sql)
        self.assertEqual(migration.down_revision, "0016_qwen_provider_id")


number_spec = importlib.util.spec_from_file_location(
    "agent_run_attempt_no_migration", MIGRATION_PATH.with_name("0018_agent_run_attempt_no.py"),
)
number_migration = importlib.util.module_from_spec(number_spec)
number_spec.loader.exec_module(number_migration)


class RunAttemptNumberPostgresDDLTest(unittest.TestCase):
    def test_upgrade_and_downgrade_order(self):
        buffer = io.StringIO()
        operations = Operations(MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer},
        ))
        with patch.object(number_migration, "op", operations):
            number_migration.upgrade()
            number_migration.downgrade()
        sql = buffer.getvalue()
        self.assertLess(sql.index("DROP CONSTRAINT fk_agent_run_current_attempt"),
                        sql.index("DROP CONSTRAINT uq_agent_run_attempt_run_id_id"))
        self.assertLess(sql.index("UPDATE agent_run_attempt"),
                        sql.index("ALTER COLUMN attempt_no SET NOT NULL"))
        self.assertLess(sql.index("ADD CONSTRAINT uq_agent_run_attempt_run_id_id"),
                        sql.index("ADD CONSTRAINT fk_agent_run_current_attempt"))
        self.assertIn("UNIQUE (run_id, attempt_no)", sql)


class RunAttemptNumberMigrationTest(RunAttemptMigrationTest):
    def migrate_number(self, direction="upgrade"):
        with patch.object(number_migration, "op", self.operations):
            getattr(number_migration, direction)()

    def test_number_backfill_and_roundtrip_preserve_history(self):
        self.migrate()
        self.db.execute(sa.text("""
            INSERT INTO agent_run_attempt (id, run_id, worker_id, status, started_at)
            VALUES ('b', 'run-0', 'worker-1', 'completed', '2026-01-01 00:00:00'),
                   ('a', 'run-0', 'worker-1', 'failed', '2026-01-01 00:00:00'),
                   ('c', 'run-1', 'worker-2', 'running', '2026-01-02 00:00:00')
        """))
        self.db.execute(sa.text("UPDATE agent_run SET current_attempt_id='b', owner_worker_id='worker-1' WHERE id='run-0'"))
        self.migrate_number()
        self.assert_legacy_unchanged()
        inspector = sa.inspect(self.db)
        self.assertNotIn("current_attempt_id", {c["name"] for c in inspector.get_columns("agent_run")})
        self.assertNotIn("owner_worker_id", {c["name"] for c in inspector.get_columns("agent_run")})
        self.assertEqual(self.db.scalar(sa.text("SELECT worker_id FROM agent_run WHERE id='run-0'")), "worker-1")
        self.assertEqual(self.db.execute(sa.text(
            "SELECT id, worker_id FROM agent_run_attempt ORDER BY id"
        )).all(), [("a", "worker-1"), ("b", "worker-1"), ("c", "worker-2")])
        self.assertFalse(any(fk["referred_table"] == "agent_run_attempt"
                             for fk in inspector.get_foreign_keys("agent_run")))
        self.assertEqual(self.db.execute(sa.text(
            "SELECT id, attempt_no FROM agent_run_attempt ORDER BY id"
        )).all(), [("a", 1), ("b", 2), ("c", 1)])
        uniques = [c["column_names"] for c in inspector.get_unique_constraints("agent_run_attempt")]
        self.assertIn(["run_id", "attempt_no"], uniques)
        self.assertNotIn(["run_id", "id"], uniques)
        self.assertFalse(next(c for c in inspector.get_columns("agent_run_attempt")
                              if c["name"] == "attempt_no")["nullable"])
        self.migrate_number("downgrade")
        self.assertEqual(self.db.scalar(sa.text("SELECT COUNT(*) FROM agent_run_attempt")), 3)
        self.assertIsNone(self.db.scalar(sa.text("SELECT current_attempt_id FROM agent_run WHERE id='run-0'")))
        self.assertEqual(self.db.scalar(sa.text("SELECT owner_worker_id FROM agent_run WHERE id='run-0'")), "worker-1")
        self.migrate_number()
        self.assert_legacy_unchanged()

    def test_empty_upgrade(self):
        self.migrate()
        self.migrate_number()
        self.assert_legacy_unchanged()
        self.assertEqual(self.db.scalar(sa.text("SELECT COUNT(*) FROM agent_run_attempt")), 0)


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresRunAttemptNumberMigrationTest(RunAttemptNumberMigrationTest):
    database_url = POSTGRES_URL


lease_spec = importlib.util.spec_from_file_location(
    "agent_run_attempt_lease_migration", MIGRATION_PATH.with_name("0022_agent_run_attempt_lease.py"),
)
lease_migration = importlib.util.module_from_spec(lease_spec)
lease_spec.loader.exec_module(lease_migration)
execution_spec = importlib.util.spec_from_file_location(
    "agent_run_execution_migration", MIGRATION_PATH.with_name("0029_agent_run_execution.py"),
)
execution_migration = importlib.util.module_from_spec(execution_spec)
execution_spec.loader.exec_module(execution_migration)


class RunExecutionRenameMigrationTest(DatabaseTestCase):
    def setUp(self):
        super().setUp()
        sa.Table("agent_run", sa.MetaData(), sa.Column("id", sa.String(64), primary_key=True)).create(self.db)
        self.operations = Operations(MigrationContext.configure(self.db))
        for version in (migration, number_migration, lease_migration):
            with patch.object(version, "op", self.operations):
                version.upgrade()
        self.db.execute(sa.text("INSERT INTO agent_run (id) VALUES ('run-1'), ('run-2')"))
        legacy = sa.Table("agent_run_attempt", sa.MetaData(), autoload_with=self.db)
        now = datetime(2026, 11, 12, tzinfo=UTC)
        self.db.execute(legacy.insert(), [
            dict(id="execution-1", run_id="run-1", attempt_no=1, worker_id="worker-1:1",
                 status="retry_released", started_at=now, heartbeat_at=now, lease_expires_at=now,
                 finished_at=now, error="preparation failed", error_type="RuntimeError"),
            dict(id="execution-2", run_id="run-1", attempt_no=2, worker_id="worker-1:2",
                 status="running", started_at=now, heartbeat_at=now, lease_expires_at=now,
                 finished_at=None, error=None, error_type=None),
            dict(id="execution-3", run_id="run-2", attempt_no=1, worker_id="worker-2:1",
                 status="running", started_at=now, heartbeat_at=now, lease_expires_at=now,
                 finished_at=None, error=None, error_type=None),
        ])
        self.original = [dict(row) for row in self.db.execute(sa.select(legacy).order_by(legacy.c.id)).mappings()]

    def rename(self, direction="upgrade"):
        with patch.object(execution_migration, "op", self.operations):
            getattr(execution_migration, direction)()

    def test_roundtrip_preserves_execution_history_and_lease_fields(self):
        self.rename()
        inspector = sa.inspect(self.db)
        self.assertNotIn("agent_run_attempt", inspector.get_table_names())
        table = AgentRunExecution.__table__
        expected = [{("execution_no" if key == "attempt_no" else key): value for key, value in row.items()}
                    for row in self.original]
        self.assertEqual(self.db.execute(sa.select(table).order_by(table.c.id)).mappings().all(), expected)
        self.assertEqual(inspector.get_foreign_keys(table.name)[0]["name"], "fk_agent_run_execution_run")
        self.assertEqual(inspector.get_unique_constraints(table.name)[0]["name"], "uq_agent_run_execution_run_no")
        # PostgreSQL 会同时反射唯一约束和支撑该约束的索引。约束名称已在上面单独验证。
        self.assertEqual({index["name"] for index in inspector.get_indexes(table.name) if not index.get("duplicates_constraint")}, {
            "ix_agent_run_execution_run_started", "ix_agent_run_execution_lease", "uq_agent_run_execution_one_open",
        })
        self.rename("downgrade")
        self.assertNotIn("agent_run_execution", sa.inspect(self.db).get_table_names())
        legacy = sa.Table("agent_run_attempt", sa.MetaData(), autoload_with=self.db)
        self.assertEqual(self.db.execute(sa.select(legacy).order_by(legacy.c.id)).mappings().all(), self.original)
        self.rename()
        self.assertEqual(self.db.scalar(sa.select(sa.func.count()).select_from(table)), 3)

    def test_renamed_constraints_keep_uniqueness_and_cascade(self):
        self.rename()
        table = AgentRunExecution.__table__
        values = dict(id="new", run_id="run-1", worker_id="worker-new", status="running")
        self.assert_integrity_error(table.insert().values(**values, execution_no=1, finished_at=datetime.now(UTC)))
        self.assert_integrity_error(table.insert().values(**values, execution_no=3))
        self.assert_integrity_error(table.insert().values(**{**values, "run_id": "missing"}, execution_no=1))
        self.db.execute(sa.text("DELETE FROM agent_run WHERE id='run-1'"))
        self.assertEqual(self.db.execute(sa.select(table.c.id)).scalars().all(), ["execution-3"])


@unittest.skipUnless(POSTGRES_URL, "未配置独立 PostgreSQL 结构测试数据库")
class PostgresRunExecutionRenameMigrationTest(RunExecutionRenameMigrationTest):
    database_url = POSTGRES_URL


class RunExecutionRenamePostgresDDLTest(unittest.TestCase):
    def test_postgres_renames_without_rebuilding_or_rewriting_rows(self):
        buffer = io.StringIO()
        operations = Operations(MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer},
        ))
        with patch.object(execution_migration, "op", operations):
            execution_migration.upgrade()
            execution_migration.downgrade()
        sql = buffer.getvalue()
        self.assertIn("ALTER TABLE agent_run_attempt RENAME TO agent_run_execution", sql)
        self.assertIn("RENAME attempt_no TO execution_no", sql)
        self.assertIn("RENAME execution_no TO attempt_no", sql)
        self.assertIn("RENAME CONSTRAINT fk_agent_run_attempt_run TO fk_agent_run_execution_run", sql)
        self.assertIn("ALTER INDEX IF EXISTS uq_agent_run_attempt_one_open RENAME TO uq_agent_run_execution_one_open", sql)
        for forbidden in ("DROP TABLE", "CREATE TABLE", "INSERT INTO", "UPDATE ", "DELETE FROM"):
            self.assertNotIn(forbidden, sql)


if __name__ == "__main__":
    unittest.main()
