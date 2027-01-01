"""执行记录的结构和外键验证。"""

import os
import unittest
import uuid
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers

from backend.infrastructure.database import AgentRunExecution, AgentTurn
from backend.infrastructure.database.models import AgentRun, AgentSession, Message, Project, User
from test import PROJECT_ROOT
from test.support.schema import create_test_tables

POSTGRES_URL = os.environ.get("AGENT_STACK_SCHEMA_TEST_POSTGRES_URL")


class RunExecutionSchemaTest(unittest.TestCase):
    database_url = "sqlite://"

    def setUp(self):
        configure_mappers()
        self.engine = sa.create_engine(self.database_url)
        self.addCleanup(self.engine.dispose)
        self.db = self.enterContext(self.engine.connect())
        if self.db.dialect.name == "postgresql":
            # 独立 schema 和迁移与测试数据一起回滚，验证真正部署的外键与部分唯一索引。
            schema = "execution_test_" + uuid.uuid4().hex
            self.db.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            self.db.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            command.upgrade(Config(PROJECT_ROOT / "alembic.ini", attributes={"connection": self.db}), "head")
        else:
            self.db.exec_driver_sql("PRAGMA foreign_keys=ON")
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

    def assert_integrity_error(self, statement):
        with self.assertRaises(IntegrityError), self.db.begin_nested():
            self.db.execute(statement)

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
