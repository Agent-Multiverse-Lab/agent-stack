"""启动只补表结构，不按 Agent 身份重写 Run 的执行类型。

使用 SQLite 执行数据 SQL，适配 to_regclass 和 ADD COLUMN IF NOT EXISTS。
这里只创建最小测试表，DDL 与并发行为另用真实 PostgreSQL 验证。
"""

import sqlite3
import unittest
from contextlib import asynccontextmanager
from unittest.mock import Mock, patch

from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateTable

from backend.infrastructure.database.manger import Base, PostgreManger


class _SQLiteStartupConnection:
    def __init__(self, db):
        self.db = db
        self.statements = []
        db.create_function("to_regclass", 1, self._table_name)
        # 根据真实建表结果模拟 PostgreSQL 列目录，重复启动时也要核实迁移字段。
        db.execute(
            "CREATE TEMP VIEW pg_attribute AS "
            "SELECT t.name AS attrelid, c.name AS attname, 0 AS attisdropped "
            "FROM sqlite_master AS t JOIN pragma_table_info(t.name) AS c WHERE t.type = 'table'"
        )

    def _table_name(self, name):
        row = self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name.strip('"'),)).fetchone()
        return row[0] if row else None

    async def run_sync(self, callback):
        return callback(self.db)

    async def scalar(self, statement):
        return self.db.execute(str(statement)).fetchone()[0]

    async def execute(self, statement):
        sql = str(statement)
        self.statements.append(sql)
        add_column_prefix = "ALTER TABLE agent_run ADD COLUMN IF NOT EXISTS "
        if sql.startswith(add_column_prefix):
            column_name = sql.removeprefix(add_column_prefix).split(maxsplit=1)[0]
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(agent_run)")}
            if column_name in columns:
                return
            sql = sql.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN", 1)
        return self.db.execute(sql)


class PostgresStartupRunTypeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.connection = _SQLiteStartupConnection(self.db)

        @asynccontextmanager
        async def begin():
            with self.db:
                yield self.connection

        self.manager = PostgreManger()
        self.manager.engine = Mock(begin=begin)
        self.manager.initialized = True

        def create_all(*, bind, checkfirst):
            self.assertTrue(checkfirst)
            # 直接使用注册的 ORM 表结构，覆盖默认部门创建及第二次启动的身份字段检查。
            for table in ("user", "department", "knowledge_identity"):
                ddl = CreateTable(Base.metadata.tables[table], if_not_exists=checkfirst)
                bind.execute(str(ddl.compile(dialect=sqlite.dialect())))
            bind.execute(
                "CREATE TABLE IF NOT EXISTS agent_run "
                "(id INTEGER PRIMARY KEY, agent_id TEXT, agent_status TEXT)"
            )
            bind.execute("CREATE TABLE IF NOT EXISTS message (agent_run_id TEXT, operation_id TEXT)")

        create_all_patch = patch.object(Base.metadata, "create_all", side_effect=create_all)
        self.create_all = create_all_patch.start()
        self.addCleanup(create_all_patch.stop)

    async def test_old_session_relation_requires_upgrade_before_creating_tables(self):
        self.db.execute("CREATE TABLE subagent_session_relation (id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(RuntimeError, "0043_peer_agents"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

    async def test_repeated_startup_preserves_run_types_and_lifecycle_states(self):
        self.db.execute("CREATE TABLE agent (slug TEXT PRIMARY KEY, role TEXT)")
        self.db.executemany(
            "INSERT INTO agent VALUES (?, ?)",
            [("leader", "leader"), ("child", "subagent")],
        )
        self.db.execute(
            "CREATE TABLE agent_run (id INTEGER PRIMARY KEY, agent_id TEXT, "
            "run_type VARCHAR(32) NOT NULL DEFAULT 'chat', agent_status TEXT)"
        )
        rows = [
            (i, agent, run_type, status)
            for i, (agent, run_type, status) in enumerate(
                (agent, run_type, status)
                for agent in ("leader", "child")
                for run_type in ("chat", "subagent", "resume")
                for status in ("pending", "queued", "running", "cancel_requested", "completed", "failed", "cancelled", "interrupted")
            )
        ]
        self.db.executemany("INSERT INTO agent_run VALUES (?, ?, ?, ?)", rows)
        select_runs = "SELECT id, agent_id, run_type, agent_status FROM agent_run ORDER BY id"
        for _ in range(3):
            await self.manager.ensure_tables_exist()
            self.assertEqual(self.db.execute(select_runs).fetchall(), rows)
        # Agent 的角色后来变化，也不应追溯重写已有 Run。
        self.db.execute("UPDATE agent SET role = 'subagent' WHERE slug = 'leader'")
        self.db.execute("UPDATE agent SET role = 'leader' WHERE slug = 'child'")
        await self.manager.create_tables()
        self.assertEqual(self.db.execute(select_runs).fetchall(), rows)
        self.assertEqual(self.create_all.call_count, 4)
        for call in self.create_all.call_args_list:
            self.assertEqual(call.kwargs, {"bind": self.db, "checkfirst": True})
        self.assertFalse(any(sql.lstrip().upper().startswith("UPDATE ") for sql in self.connection.statements))

    async def test_legacy_schema_still_gets_column_and_index_idempotently(self):
        self.db.execute("CREATE TABLE agent_run (id INTEGER PRIMARY KEY, agent_id TEXT, agent_status TEXT)")
        self.db.execute("INSERT INTO agent_run VALUES (1, 'leader', 'completed')")
        for _ in range(2):
            await self.manager.ensure_tables_exist()
        self.assertEqual(
            self.db.execute(
                "SELECT id, agent_id, agent_status, run_type, heartbeat_at, lease_expires_at FROM agent_run"
            ).fetchall(),
            [(1, "leader", "completed", "chat", None, None)],
        )
        index_names = {row[1] for row in self.db.execute("PRAGMA index_list(agent_run)")}
        self.assertIn("ix_agent_run_run_type", index_names)
        self.assertEqual(
            [row[2] for row in self.db.execute("PRAGMA index_info(ix_agent_run_lease)")],
            ["agent_status", "lease_expires_at"],
        )

    async def test_legacy_sessions_require_migration_before_bootstrap(self):
        self.db.execute("CREATE TABLE conversation (id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(RuntimeError, "alembic upgrade head"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

    async def test_existing_runs_require_turn_migration_before_bootstrap(self):
        self.db.execute("CREATE TABLE agent_session (id INTEGER PRIMARY KEY)")
        self.db.execute("CREATE TABLE agent_run (id TEXT PRIMARY KEY, agent_session_id INTEGER)")
        with self.assertRaisesRegex(RuntimeError, "0040_agent_turn"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

    async def test_existing_turns_require_recovery_migrations_before_bootstrap(self):
        self.db.execute("CREATE TABLE agent_run (id TEXT PRIMARY KEY)")
        self.db.execute("CREATE TABLE agent_turn (id TEXT PRIMARY KEY)")
        with self.assertRaisesRegex(RuntimeError, "0051 和 0052"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

    async def test_existing_sessions_require_queue_pause_migration(self):
        self.db.execute("CREATE TABLE agent_session (id INTEGER PRIMARY KEY)")
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "0053_cooperation_queue_pause"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()
        self.db.execute("ALTER TABLE agent_session ADD COLUMN queue_paused INTEGER")
        for table, column in (("agent_session", "workdir_path"), ("project", "workdir_path"), ("project", "managed")):
            self.db.commit()
            with self.assertRaisesRegex(RuntimeError, "0057_workspace_binding"):
                await self.manager.ensure_tables_exist()
            self.create_all.assert_not_called()
            if table == "project" and column == "workdir_path":
                self.db.execute("CREATE TABLE project (id INTEGER PRIMARY KEY)")
            self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        await self.manager.ensure_tables_exist()
        self.create_all.assert_called_once()

    async def test_old_docker_sandbox_needs_command_migration(self):
        self.db.execute("CREATE TABLE docker_sandbox (run_id TEXT PRIMARY KEY)")
        with self.assertRaisesRegex(RuntimeError, "0056_docker_commands"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

    async def test_existing_skills_require_version_migration_before_bootstrap(self):
        self.db.execute("CREATE TABLE skill (id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(RuntimeError, "0058_skill_versions"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()
        self.db.execute("CREATE TABLE skill_version (id INTEGER PRIMARY KEY)")
        await self.manager.ensure_tables_exist()
        self.create_all.assert_called_once()

    async def test_existing_knowledge_identities_require_directory_upgrade(self):
        self.db.execute("CREATE TABLE knowledge_identity (uid TEXT PRIMARY KEY, department_id INTEGER)")
        self.db.execute("INSERT INTO knowledge_identity VALUES ('owner', 7)")
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "0071_departments"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()
        self.assertIsNone(self.connection._table_name("department"))

        self.db.execute("CREATE TABLE department (id INTEGER PRIMARY KEY, name TEXT, is_active INTEGER)")
        self.db.execute("INSERT INTO department VALUES (1, '原默认部门', 0), (7, '研发', 1)")
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "0071_departments"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()

        self.db.execute("ALTER TABLE knowledge_identity ADD COLUMN is_department_admin INTEGER NOT NULL DEFAULT 0")
        await self.manager.ensure_tables_exist()
        self.assertEqual(self.db.execute("SELECT * FROM knowledge_identity").fetchall(), [("owner", 7, 0)])
        self.assertEqual(
            self.db.execute("SELECT * FROM department ORDER BY id").fetchall(),
            [(1, "原默认部门", 0), (7, "研发", 1)],
        )

    async def test_existing_users_require_app_identity_upgrade_before_creating_tables(self):
        self.db.execute('CREATE TABLE "user" (uid TEXT PRIMARY KEY)')
        self.db.execute('INSERT INTO "user" VALUES (?)', ("owner",))
        self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "0066_api_apps"):
            await self.manager.ensure_tables_exist()
        self.create_all.assert_not_called()
        self.assertIsNone(self.connection._table_name("department"))

        self.db.execute('ALTER TABLE "user" ADD COLUMN is_app_user INTEGER NOT NULL DEFAULT 0')
        await self.manager.ensure_tables_exist()
        self.assertEqual(self.db.execute('SELECT * FROM "user"').fetchall(), [("owner", 0)])

    async def test_empty_database_still_invokes_create_all(self):
        await self.manager.ensure_tables_exist()
        self.create_all.assert_called_once_with(bind=self.db, checkfirst=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agent_run").fetchone()[0], 0)
        self.assertIn("run_type", {row[1] for row in self.db.execute("PRAGMA table_info(agent_run)")})
        await self.manager.ensure_tables_exist()
        self.assertEqual(
            self.db.execute("SELECT id, name, is_active FROM department").fetchall(),
            [(1, "默认部门", 1)],
        )
        self.assertEqual(self.db.execute("SELECT count(*) FROM knowledge_identity").fetchone()[0], 0)

    async def test_uninitialized_manager_does_not_execute_sql(self):
        self.manager.initialized = False
        with self.assertRaisesRegex(RuntimeError, "not initialized"):
            await self.manager.ensure_tables_exist()
        self.assertEqual(self.connection.statements, [])
        self.create_all.assert_not_called()


if __name__ == "__main__":
    unittest.main()
