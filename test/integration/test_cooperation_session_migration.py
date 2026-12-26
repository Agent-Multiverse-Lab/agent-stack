"""历史会话树只沿有效且同属一个用户的关系回填。"""

from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_cooperation_session_backfill_and_downgrade():
    migration = import_module("migrate.versions.0048_cooperation_sessions")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        sql = conn.exec_driver_sql
        sql("""CREATE TABLE agent_session (
            id INTEGER PRIMARY KEY, uid TEXT, thread_id TEXT, project_id TEXT, deleted_at TEXT)""")
        sql("""CREATE TABLE agent_session_relation (
            parent_agent_session_id INTEGER, child_agent_session_id INTEGER, uid TEXT, deleted_at TEXT)""")
        sql("""INSERT INTO agent_session VALUES
            (1,'u','a','p',NULL),(2,'u','b',NULL,NULL),(3,'u','c',NULL,NULL),
            (4,'v','foreign',NULL,NULL),(5,'u','gone',NULL,'deleted'),(6,'u','detached',NULL,NULL)""")
        sql("""INSERT INTO agent_session_relation VALUES
            (1,2,'u',NULL),(2,3,'u',NULL),(1,4,'u',NULL),(2,5,'u',NULL),(1,6,'u','removed')""")
        migration.upgrade()
        rows = sql("SELECT tree_root_thread_id, cooperation_path, project_id FROM agent_session ORDER BY id").all()
        assert rows == [
            ("a", "/root", "p"), ("a", "/root/child-2", "p"), ("a", "/root/child-2/child-3", "p"),
            (None, None, None), (None, None, None), ("detached", "/root", None),
        ]
        migration.downgrade()
        assert {item["name"] for item in inspect(conn).get_columns("agent_session")} == {
            "id", "uid", "thread_id", "project_id", "deleted_at",
        }
        assert sql("SELECT count(*) FROM agent_session").scalar() == 6
    engine.dispose()


def test_runtime_cleanup_migration_preserves_existing_runs():
    migration = import_module("migrate.versions.0051_runtime_cleanup")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.exec_driver_sql("CREATE TABLE agent_run (id TEXT PRIMARY KEY, thread_id TEXT)")
        conn.exec_driver_sql("INSERT INTO agent_run VALUES ('r1', 't1')")
        migration.upgrade()
        assert conn.exec_driver_sql("SELECT runtime_cleanup_pending, checkpoint_cleanup_pending FROM agent_run").one() == (0, 0)
        migration.downgrade()
        assert [column["name"] for column in inspect(conn).get_columns("agent_run")] == ["id", "thread_id"]
        assert conn.exec_driver_sql("SELECT id FROM agent_run").scalar() == "r1"
    engine.dispose()


def test_queue_pause_backfill_only_applies_to_pending_work_in_stopped_trees():
    migration = import_module("migrate.versions.0053_cooperation_queue_pause")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        sql = conn.exec_driver_sql
        sql("""CREATE TABLE agent_session (
            uid TEXT, thread_id TEXT PRIMARY KEY, tree_root_thread_id TEXT,
            cooperation_stopped BOOLEAN, deleted_at TEXT)""")
        sql("CREATE TABLE agent_run_request (uid TEXT, thread_id TEXT, status TEXT)")
        sql("""INSERT INTO agent_session VALUES
            ('u','main',NULL,1,NULL), ('u','left','main',0,NULL), ('u','right','main',0,NULL),
            ('u','other','other',0,NULL), ('v','foreign','main',0,NULL), ('u','gone','main',0,'deleted')""")
        sql("""INSERT INTO agent_run_request VALUES
            ('u','main','queued'), ('u','left','queued'), ('u','right','dispatched'),
            ('u','other','queued'), ('v','foreign','queued'), ('u','gone','queued')""")
        migration.upgrade()
        assert set(sql("SELECT thread_id FROM agent_session WHERE queue_paused").scalars()) == {"main", "left"}
        migration.downgrade()
        assert "queue_paused" not in {column["name"] for column in inspect(conn).get_columns("agent_session")}
        assert sql("SELECT count(*) FROM agent_run_request").scalar() == 6
    engine.dispose()


def test_cooperation_stop_defaults_to_running_for_existing_trees():
    migration = import_module("migrate.versions.0050_cooperation_runtime")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.exec_driver_sql("CREATE TABLE agent_session (id INTEGER PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO agent_session VALUES (1)")
        migration.upgrade()
        assert conn.exec_driver_sql("SELECT cooperation_stopped FROM agent_session").scalar() == 0
        migration.downgrade()
        assert [column["name"] for column in inspect(conn).get_columns("agent_session")] == ["id"]
    engine.dispose()
