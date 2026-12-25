"""Docker 命令迁移只在临时 PostgreSQL schema 中运行。"""

import os
from importlib import import_module
from unittest import IsolatedAsyncioTestCase, skipUnless
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine


class DockerMigrationTest(IsolatedAsyncioTestCase):
    @skipUnless(os.getenv("SANDBOX_TEST_POSTGRES_URL"), "requires a test PostgreSQL database")
    async def test_upgrade_marks_legacy_executions_and_refuses_downgrade_until_idle(self):
        engine = create_async_engine(os.environ["SANDBOX_TEST_POSTGRES_URL"])
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as db:
            schema = "docker_migration_" + uuid4().hex
            await db.execute(text(f"CREATE SCHEMA {schema}"))
            await db.execute(text(f"SET LOCAL search_path TO {schema}"))
            await db.run_sync(self.check_migration)
            await db.rollback()

    def check_migration(self, conn):
        sandbox = import_module("migrate.versions.0055_docker_sandbox")
        commands = import_module("migrate.versions.0056_docker_commands")
        sql = conn.exec_driver_sql
        with Operations.context(MigrationContext.configure(conn)):
            sandbox.upgrade()
            sql("""INSERT INTO docker_sandbox (run_id, generation, container_id, owner, command_id, deadline)
                   VALUES ('old', 'g1', 'c1', 'a', 'cmd', NOW()), ('idle', 'g2', 'c2', 'b', NULL, NULL)""")
            commands.upgrade()
            self.assertEqual(sql("SELECT run_id FROM docker_sandbox WHERE cleanup_requested").scalars().all(), ["old"])
            self.assertNotIn("command_id", {col["name"] for col in inspect(conn).get_columns("docker_sandbox")})
            sql("INSERT INTO docker_command (command_id, run_id, deadline) VALUES ('new', 'idle', NOW())")
            commands.upgrade()
            with self.assertRaisesRegex(RuntimeError, "Docker 命令全部结束"):
                commands.downgrade()
            sql("DELETE FROM docker_sandbox WHERE run_id = 'idle'")
            self.assertEqual(sql("SELECT count(*) FROM docker_command").scalar(), 0)
            commands.downgrade()
            self.assertEqual(sql("SELECT run_id, command_id, deadline, cleanup_requested FROM docker_sandbox").one(), ("old", None, None, True))
