"""Project HTTP 契约、真实 Repository SQL 与迁移验证。"""

import base64
import importlib.util
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.public_v1.agents import public_agents_router
from backend.api.router.workspace.projects import router as project_router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, AgentSessionRelation, AgentTurn, Message, Project, User
from backend.services.agent_service import attachments as attachment_service
from backend.services.agent_service import projects as project_service
from backend.services.agent_service.repositories import AgentSessionRepository, ProjectRepository
from backend.services.agent_service.sessions import management as thread_service
from backend.services.workspace_service import files as sandbox_service
from backend.services.workspace_service import mentions as mention_file_service
from backend.services.workspace_service.bindings import WorkdirUnavailable, workspace_root_for
from test import PROJECT_ROOT
from test.support.sqlite import AsyncSessionAdapter


class ChatProjectsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        for model in (User, Project, AgentSession, AgentTurn, AgentRun, AgentRunRequest, Message, AgentSessionRelation):
            model.__table__.create(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.projects = ProjectRepository(self.db)
        self.agent_sessions = AgentSessionRepository(self.db)
        self.app = FastAPI()
        self.app.include_router(project_router, prefix="/api")
        self.app.include_router(public_agents_router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="user-1")

    async def agent_session(self, uid="user-1", project_id=None):
        count = self.session.query(AgentSession).count()
        return await self.agent_sessions.create_agent_session(
            uid=uid, thread_id=f"thread-{count}", agent_slug="leader", title=f"Thread {count}", project_id=project_id,
        )

    async def linked_project(self, root):
        (root / "workspaces/user-1/test").mkdir(parents=True)
        return await project_service.create_project(self.db, uid="user-1", name="Test", workdir_path="test")

    async def test_legacy_and_linked_folders_preserve_existing_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        home = root / "workspaces/user-1"
        home.mkdir(parents=True)
        (home / "old.txt").write_bytes(b"legacy")
        old = await self.agent_session()
        legacy = await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=old.thread_id, path="/workspace/old.txt",
        )
        self.assertEqual(legacy, (b"legacy", "old.txt"))
        first = await self.linked_project(root)
        directory = home / first["workdir_path"]
        self.assertTrue(directory.is_dir())
        (directory / "keep.txt").write_bytes(b"linked")
        candidates = await mention_file_service.search_files(
            self.db, uid="user-1", thread_id=None, project_id=first["project_id"], query=".txt",
        )
        self.assertEqual([item.path for item in candidates], ["/workspace/keep.txt"])
        with self.assertRaises(LookupError):
            await mention_file_service.search_files(
                self.db, uid="user-2", thread_id=None, project_id=first["project_id"], query="",
            )
        shared = await project_service.create_project(
            self.db, uid="user-1", name="Linked", workdir_path=first["workdir_path"],
        )
        self.assertNotEqual(shared["project_id"], first["project_id"])
        member = await self.agent_session(project_id=shared["project_id"])
        member.workdir_path = shared["workdir_path"]
        await self.db.flush()
        self.assertEqual(await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=member.thread_id, path="/workspace/keep.txt",
        ), (b"linked", "keep.txt"))
        with self.assertRaises(FileNotFoundError):
            await sandbox_service.download_workspace_file(
                self.db, uid="user-1", thread_id=member.thread_id, path="/workspace/old.txt",
            )
        self.assertEqual(await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=old.thread_id, path="/workspace/old.txt",
        ), legacy)
        await project_service.delete_project(self.db, uid="user-1", project_id=first["project_id"])
        self.assertEqual((directory / "keep.txt").read_bytes(), b"linked")
        self.assertIsNone(old.deleted_at)
        self.assertIsNone(old.project_id)
        self.assertEqual((home / "old.txt").read_bytes(), b"legacy")

    async def test_implicit_directory_skips_existing_and_missing_reserved_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        self.enterContext(patch("backend.services.workspace_service.bindings._date", return_value="20261226"))
        self.enterContext(patch.object(project_service, "uuid4", return_value="abcdef-project"))
        base = "projects/20261226/abcdef"
        (root / "workspaces/user-1" / base).mkdir(parents=True)
        await self.projects.create("user-1", "Reserved", workdir_path=base + "-1")
        project = await project_service.create_implicit_project(self.db, uid="user-1")
        self.assertEqual(project.workdir_path, base + "-2")
        self.assertFalse((root / "workspaces/user-1" / (base + "-1")).exists())

    async def test_implicit_history_links_folder_without_reassigning_the_session(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        self.enterContext(patch.object(config, "default_chat_model", ""))
        users = self.enterContext(patch("backend.services.identity_service.accounts.UserRepository"))
        users.return_value.get_by_uid = AsyncMock(return_value=SimpleNamespace(uid="user-1"))
        agents = self.enterContext(patch.object(thread_service, "AgentRepository"))
        agents.return_value.get_by_slug_for_run_type = AsyncMock(
            return_value=SimpleNamespace(slug="leader", backend_id="leader", agent_config={}),
        )
        args = dict(uid="user-1", agent_id="leader", metadata=None)
        original = await thread_service.create_thread(self.db, title="Original", **args)
        second = await thread_service.create_thread(self.db, title="Second", **args)
        self.assertNotEqual(original.project_id, second.project_id)
        self.assertRegex(original.workdir_path, rf"^projects/\d{{8}}/{original.project_id[:6]}$")
        self.assertTrue(self.session.query(Project).filter_by(project_id=original.project_id, selection_status="implicit").one().managed)
        self.assertEqual(await self.projects.list_for_user("user-1"), [])
        with self.assertRaises(LookupError):
            await thread_service.create_thread(self.db, title=None, project_id=original.project_id, **args)
        workdir = root / "workspaces/user-1" / original.workdir_path
        (workdir / "result.txt").write_bytes(b"original")
        message = Message(agent_session_id=original.id, role="user", content="history")
        self.db.add(message)
        await self.db.flush()
        ids = (original.id, original.project_id, message.id)
        foreign = await self.projects.create("user-2", "Other", workdir_path="private")
        private = await self.agent_session("user-2", foreign.project_id)
        private.workdir_path = "private"
        await self.db.flush()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            base = "/api/v1/agents/sessions"
            history = "/api/projects/history-candidates"
            self.assertEqual((await client.get(history, params={"limit": 1})).json()["has_more"], True)
            rows = (await client.get(history, params={"query": "ORIGINAL"})).json()["items"]
            self.assertEqual([item["workdir_path"] for item in rows], [original.workdir_path])
            hidden = f"/api/projects/{original.project_id}"
            self.assertEqual((await client.put(hidden, json={"name": "Renamed"})).status_code, 404)
            self.assertEqual((await client.delete(hidden)).status_code, 404)
            created = await client.post("/api/projects", json={"name": "Linked", "workdir_path": rows[0]["workdir_path"]})
            linked = created.json()["project_id"]
            new = await thread_service.create_thread(self.db, title="New", project_id=linked, **args)
            self.assertEqual(new.workdir_path, original.workdir_path)
            self.assertNotEqual(new.project_id, original.project_id)
            self.assertEqual(len((await client.get(history)).json()["items"]), 2)
            for target in (linked, None):
                response = await client.post(f"{base}/{original.thread_id}", json={"project_id": target})
                self.assertEqual(response.status_code, 422)
            for params, expected in [({"unassigned": True}, [original, second]), ({"project_id": linked}, [new])]:
                page = await client.get(base, params=params)
                self.assertCountEqual([row["thread_id"] for row in page.json()["items"]], [row.thread_id for row in expected])
            self.assertEqual((await client.delete(f"/api/projects/{linked}")).status_code, 204)
        self.session.expire_all()
        self.assertIsNotNone(new.deleted_at)
        self.assertIsNone(original.deleted_at)
        self.assertEqual((original.id, original.project_id, message.id), ids)
        self.assertEqual(message.content, "history")
        self.assertEqual(await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=original.thread_id, path="/workspace/result.txt",
        ), (b"original", "result.txt"))

    async def test_bound_project_waits_for_turn_then_archives_without_removing_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        project = await self.linked_project(root)
        member = await self.agent_session(project_id=project["project_id"])
        member.workdir_path = project["workdir_path"]
        output = root / "workspaces/user-1" / member.workdir_path / "result.txt"
        output.write_bytes(b"keep")
        turn = AgentTurn(agent_session_id=member.id)
        self.db.add(turn)
        await self.db.flush()
        with self.assertRaisesRegex(ValueError, "未完成"):
            await project_service.delete_project(self.db, uid="user-1", project_id=member.project_id)
        self.assertIsNone(member.deleted_at)
        turn.status = "completed"
        turn.finished_at = datetime.now(UTC) + timedelta(seconds=1)
        await self.db.flush()
        await project_service.delete_project(self.db, uid="user-1", project_id=member.project_id)
        self.assertIsNotNone(member.deleted_at)
        self.assertEqual(output.read_bytes(), b"keep")

    async def test_project_attachment_retry_never_replaces_user_edits(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        project = await self.linked_project(root)
        file_id = str(uuid4())
        item = SimpleNamespace(file_id=file_id, user_id=1, deleted_at=None, file_name="data.txt", file_size=3, object_name="obj")
        repository = self.enterContext(patch.object(attachment_service, "MessageAttachmentRepository"))
        repository.return_value.list_attachments_by_message_ids = AsyncMock(return_value=[(None, item)])
        storage = self.enterContext(patch.object(attachment_service, "get_storage"))
        storage.return_value.adownload_file = AsyncMock(return_value=b"abc")
        workdir = project["workdir_path"]

        async def copy():
            return await attachment_service.materialize_attachments(
                self.db, uid="user-1", user_id=1, message_id=1, workdir=workdir, file_ids=[file_id],
            )

        for _ in range(2):
            self.assertEqual(await copy(), [f"/workspace/uploads/{file_id}/data.txt"])
        local = root / "workspaces/user-1" / workdir / "uploads" / file_id / "data.txt"
        local.write_bytes(b"edit")
        with self.assertRaisesRegex(ValueError, "已修改"):
            await copy()
        self.assertEqual(local.read_bytes(), b"edit")
        item.user_id = 2
        with self.assertRaisesRegex(ValueError, "不可用"):
            await copy()

    async def test_folder_cannot_disappear_or_escape_to_another_user(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        home = root / "workspaces/user-1"
        home.mkdir(parents=True)
        elsewhere = root / "workspaces/user-2"
        elsewhere.mkdir()
        (home / "shortcut").symlink_to(elsewhere, target_is_directory=True)
        for path in ("/absolute", "../user-2", "a//b", "a/./b", "shortcut", "missing"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                await project_service.create_project(self.db, uid="user-1", name="Denied", workdir_path=path)
        self.assertFalse((home / "missing").exists())
        self.assertFalse((elsewhere / "outputs").exists())
        (home / "working").mkdir()
        self.assertEqual(workspace_root_for("user-1", "a", "working"), home / "working")
        (home / "working").rename(home / "moved")
        with self.assertRaises(WorkdirUnavailable):
            workspace_root_for("user-1", "a", "working")
        self.assertFalse((home / "working").exists())

    async def test_project_update_validation_is_owned_by_service(self):
        for fields in ({}, {"name": None}, {"pinned": None}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                await project_service.update_project(
                    None,
                    uid="user-1",
                    project_id="project-1",
                    fields=fields,
                )

    async def test_project_crud_thread_binding_and_user_isolation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        (root / "workspaces/user-1/demo").mkdir(parents=True)
        foreign = await self.projects.create("user-2", "Other user")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            self.assertEqual(422, (await client.post("/api/projects", json={"name": "  "})).status_code)
            self.assertEqual(422, (await client.post("/api/projects", json={"name": "Root"})).status_code)
            created = await client.post("/api/projects", json={"name": "  Research  ", "workdir_path": "demo"})
            self.assertEqual(200, created.status_code)
            project = created.json()
            self.assertNotIn("id", project)
            self.assertTrue(project["project_id"])
            self.assertEqual("Research", project["name"])
            self.assertFalse(project["pinned"])
            path = f'/api/projects/{project["project_id"]}'
            self.assertEqual(422, (await client.put(path, json={"name": None})).status_code)
            self.assertEqual(422, (await client.put(path, json={"pinned": None})).status_code)
            updated = await client.put(path, json={"name": "Renamed", "pinned": True})
            self.assertTrue(updated.json()["pinned"])
            self.assertEqual("Renamed", updated.json()["name"])
            listed = (await client.get("/api/projects")).json()
            self.assertEqual([project["project_id"]], [row["project_id"] for row in listed])
            agent_session = await self.agent_session(project_id=project["project_id"])
            thread_path = f"/api/v1/agents/sessions/{agent_session.thread_id}"
            self.assertEqual(422, (await client.post(thread_path, json={"project_id": foreign.project_id})).status_code)
            for method in (client.put, client.delete):
                kwargs = {"json": {"name": "Stolen"}} if method == client.put else {}
                self.assertEqual(404, (await method(f"/api/projects/{foreign.project_id}", **kwargs)).status_code)
            self.assertEqual(404, (await client.get(f"/api/v1/agents/sessions?project_id={foreign.project_id}")).status_code)
            self.assertEqual(422, (await client.get("/api/v1/agents/sessions?project_id=   ")).status_code)
            bound = await client.post(thread_path, json={"pinned": True})
            self.assertEqual(project["project_id"], bound.json()["project_id"])
            self.assertTrue(bound.json()["pinned"])
            self.assertEqual([], (await client.get("/api/v1/agents/sessions?unassigned=true")).json()["items"])
            self.assertEqual(1, len((await client.get("/api/v1/agents/sessions?is_pinned=true")).json()["items"]))
            self.assertEqual(1, len((await client.get(f'/api/v1/agents/sessions?project_id={project["project_id"]}')).json()["items"]))
            renamed = (await client.post(thread_path, json={"title": "Updated"})).json()
            self.assertEqual(project["project_id"], renamed["project_id"])
            unpinned = (await client.post(thread_path, json={"pinned": False})).json()
            self.assertEqual(unpinned["project_id"], project["project_id"])
            self.assertFalse(unpinned["pinned"])
            self.assertEqual(204, (await client.delete(path)).status_code)
            self.assertEqual(agent_session.project_id, project["project_id"])
            self.assertIsNotNone(agent_session.deleted_at)

    async def test_old_cursor_resumes_at_the_next_session_with_the_same_activity_time(self):
        now = datetime(2026, 11, 13, tzinfo=UTC)
        older, last_seen, newer = [await self.agent_session() for _ in range(3)]
        older.updated_at = last_seen.updated_at = newer.updated_at = now
        await self.db.flush()
        payload = {"version": 2, "activity_at": now.isoformat(), "conversation_id": last_seen.id, "pinned_at": None}
        cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            page = await client.get("/api/v1/agents/sessions", params={"after": cursor})
        self.assertEqual(200, page.status_code)
        self.assertEqual([older.thread_id], [item["thread_id"] for item in page.json()["items"]])
        self.assertIsNone(page.json()["next_cursor"])

    async def test_pin_keyset_crosses_ties_and_unpinned_boundary(self):
        now = datetime(2026, 11, 13, tzinfo=UTC)
        rows = [await self.agent_session() for _ in range(6)]
        for index, row in enumerate(rows):
            row.updated_at = now + timedelta(minutes=index)
        rows[0].pinned_at = rows[1].pinned_at = now
        rows[2].pinned_at = now + timedelta(minutes=1)
        # 相同置顶和活跃时间仍以 ID 排序。
        rows[0].updated_at = rows[1].updated_at = now
        await self.db.flush()
        expected = [rows[i].id for i in (2, 1, 0, 5, 4, 3)]
        actual = []
        cursor = {}
        while True:
            page = await self.agent_sessions.list_top_level_for_user(uid="user-1", limit=2, **cursor)
            if not page:
                break
            actual.extend(row.id for row, _ in page)
            last, activity = page[-1]
            cursor = {"before_activity_at": activity, "before_id": last.id, "before_pinned_at": last.pinned_at}
        self.assertEqual(expected, actual)
        pinned = await self.agent_sessions.list_top_level_for_user(uid="user-1", limit=10, pinned=True, query="Thread")
        self.assertEqual(expected[:3], [row.id for row, _ in pinned])
        encoded = thread_service._encode_cursor(now, rows[0].id, now)
        self.assertEqual((now, rows[0].id, now), thread_service._decode_cursor(encoded))

    async def test_soft_delete_and_archive_roll_back_together(self):
        project = await self.projects.create("user-1", "Rollback")
        agent_session = await self.agent_session(project_id=project.project_id)
        self.session.commit()
        await project_service.delete_project(self.db, uid="user-1", project_id=project.project_id)
        self.assertIsNotNone(agent_session.deleted_at)
        self.session.rollback()
        self.assertIsNone(project.deleted_at)
        self.assertIsNone(agent_session.deleted_at)
        self.assertEqual(project.project_id, agent_session.project_id)

    async def test_creation_rejects_foreign_project_before_creating_thread(self):
        project = await self.projects.create("user-2", "Private")
        with patch("backend.services.identity_service.accounts.UserRepository") as users:
            users.return_value.get_by_uid = AsyncMock(return_value=SimpleNamespace(uid="user-1"))
            with self.assertRaises(LookupError):
                await thread_service.create_thread(self.db, uid="user-1", agent_id="leader", title=None, metadata=None, project_id=project.project_id)
        self.assertEqual(0, self.session.query(AgentSession).count())


class ProjectMigrationTest(unittest.TestCase):
    def test_implicit_upgrade_groups_trees_without_moving_files(self):
        path = PROJECT_ROOT / "migrate/versions/0058_implicit_projects.py"
        spec = importlib.util.spec_from_file_location("implicit_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn, patch.object(migration, "op", Operations(MigrationContext.configure(conn))):
            sql = conn.exec_driver_sql
            sql("CREATE TABLE project (uid, project_id, name, managed, workdir_path)")
            sql("INSERT INTO project VALUES ('u','chosen','Demo',0,'folder')")
            sql("CREATE TABLE agent_session (id, uid, thread_id, tree_root_thread_id, workdir_path, project_id, deleted_at)")
            sql("""INSERT INTO agent_session VALUES
                (1,'u','parent','parent','agents/tasks/old',NULL,NULL),
                (2,'u','child','parent','agents/tasks/old',NULL,NULL),
                (3,'u','legacy',NULL,NULL,NULL,NULL),
                (4,'u','explicit','explicit','folder','chosen',NULL),
                (5,'u','archived',NULL,NULL,NULL,1)""")
            sessions = "SELECT * FROM agent_session ORDER BY id"
            before = sql(sessions).all()
            migration.upgrade()
            rows = sql(sessions).all()
            self.assertEqual(rows[0].project_id, rows[1].project_id)
            self.assertNotEqual(rows[0].project_id, rows[2].project_id)
            self.assertEqual(rows[3:], before[3:])
            self.assertEqual(sql("SELECT workdir_path FROM project WHERE selection_status='implicit' ORDER BY workdir_path").all(),
                             [(None,), ("agents/tasks/old",)])
            migration.downgrade()
            self.assertEqual(sql(sessions).all(), before)
            self.assertEqual(sql("SELECT project_id FROM project").all(), [("chosen",)])

    def test_workspace_upgrade_keeps_legacy_rows_and_guards_downgrade(self):
        path = PROJECT_ROOT / "migrate/versions/0057_workspace_binding.py"
        spec = importlib.util.spec_from_file_location("workspace_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection, patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
            for table in ("project", "agent_session"):
                connection.exec_driver_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
                connection.exec_driver_sql(f"INSERT INTO {table} (id) VALUES (1)")
            migration.upgrade()
            self.assertEqual(tuple(connection.exec_driver_sql("SELECT managed, workdir_path FROM project").one()), (False, None))
            self.assertIsNone(connection.exec_driver_sql("SELECT workdir_path FROM agent_session").scalar_one())
            for table in ("project", "agent_session"):
                connection.exec_driver_sql(f"UPDATE {table} SET workdir_path = 'kept'")
                with self.assertRaisesRegex(RuntimeError, "工作目录绑定"):
                    migration.downgrade()
                connection.exec_driver_sql(f"UPDATE {table} SET workdir_path = NULL")
            migration.downgrade()
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM agent_session").one(), (1,))
            self.assertEqual(connection.exec_driver_sql("SELECT * FROM project").one(), (1,))

    def test_upgrade_downgrade_preserves_conversations(self):
        path = PROJECT_ROOT / "migrate/versions/0030_project_and_pinned.py"
        spec = importlib.util.spec_from_file_location("project_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE conversation (id INTEGER PRIMARY KEY, uid VARCHAR(64), deleted_at DATETIME, updated_at DATETIME, title VARCHAR(255))")
            connection.exec_driver_sql("INSERT INTO conversation (id, uid, title) VALUES (1, 'user-1', 'Keep me')")
            with patch.object(migration, "op", Operations(MigrationContext.configure(connection))):
                migration.upgrade()
                self.assertIn("project", sa.inspect(connection).get_table_names())
                fk = sa.inspect(connection).get_foreign_keys("conversation")[0]
                self.assertEqual(["project_id"], fk["referred_columns"])
                self.assertEqual("SET NULL", fk["options"]["ondelete"])
                self.assertEqual((None, None), tuple(connection.exec_driver_sql("SELECT project_id, pinned_at FROM conversation").one()))
                migration.downgrade()
                self.assertNotIn("project", sa.inspect(connection).get_table_names())
                self.assertEqual("Keep me", connection.exec_driver_sql("SELECT title FROM conversation").scalar_one())
