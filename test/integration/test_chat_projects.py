"""Project HTTP 契约、真实 Repository SQL 与迁移验证。"""

import base64
import importlib.util
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy.orm import Session

from backend.agents.repositories import AgentSessionRepository
from backend.agents.services import session_service as thread_service
from backend.api.router.project_router import router as project_router
from backend.api.router.thread_router import creation_router
from backend.api.router.thread_router import router as thread_router
from backend.api.router.workspace_router import router as workspace_router
from backend.configs import config
from backend.database import get_db
from backend.database.models import AgentRun, AgentRunRequest, AgentSession, AgentSessionRelation, AgentTurn, Message, Project, User
from backend.database.repositories import ProjectRepository
from backend.service import project_service
from backend.utils.auth import get_current_user
from backend.workspace.bindings import user_workspace
from backend.workspace.filesystem import WORKSPACE_PATH
from test import PROJECT_ROOT
from test.support.sqlite import AsyncSessionAdapter


class ChatProjectsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(config, "user_data_dir", self.enterContext(tempfile.TemporaryDirectory())))
        for model in (User, AgentRunRequest, Project, AgentSession, AgentTurn, AgentRun, Message, AgentSessionRelation):
            model.__table__.create(self.engine)
        self.session = Session(self.engine, expire_on_commit=False)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)
        self.projects = ProjectRepository(self.db)
        self.agent_sessions = AgentSessionRepository(self.db)
        self.session.add(User(uid="user-1", email="user@example.test", password_hash="unused"))
        self.session.flush()
        agents = self.enterContext(patch.object(thread_service, "AgentRepository"))
        agents.return_value.get_by_slug_for_run_type = AsyncMock(return_value=SimpleNamespace(slug="leader", backend_id="LeaderAgent"))
        self.app = FastAPI()
        self.app.include_router(creation_router, prefix="/api")
        self.app.include_router(workspace_router, prefix="/api")
        self.app.include_router(project_router, prefix="/api")
        self.app.include_router(thread_router, prefix="/api")
        self.app.dependency_overrides[get_db] = lambda: self.db
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="user-1")

    async def agent_session(self, uid="user-1", project_id=None):
        if project_id is None:
            project_id = (await project_service.create_task_project(self.db, uid, "")).project_id
        count = self.session.query(AgentSession).count()
        return await self.agent_sessions.create_agent_session(
            uid=uid,
            thread_id=f"thread-{count}",
            agent_slug="leader",
            title=f"Thread {count}",
            project_id=project_id,
        )

    async def test_project_update_validation_is_owned_by_service(self):
        for fields in ({}, {"name": None}, {"pinned": None}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                await project_service.update_project(
                    None,
                    uid="user-1",
                    project_id="project-1",
                    fields=fields,
                )

    async def asyncSetUp(self):
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test"))

    async def create_project(self):
        for folder in ("projects", "projects/research"):
            response = await self.client.post("/api/workspace/directory", json={"path": f"{WORKSPACE_PATH}/{folder}"})
            self.assertEqual(201, response.status_code, response.text)
        payload = {"name": " Research ", "request_id": "one", "workdir": {"mode": "linked", "path": "projects/research"}}
        project = (await self.client.post("/api/projects", json=payload)).json()
        self.assertEqual("Research", project["name"])
        self.assertEqual(project, (await self.client.post("/api/projects", json=payload)).json())
        self.assertEqual(409, (await self.client.post("/api/projects", json=payload | {"name": "Other"})).status_code)
        return project["project_id"]

    async def new_thread(self, key, expected=201, **kwargs):
        response = await self.client.post("/api/agent/threads", headers={"Idempotency-Key": key}, json={"agent_id": "leader", **kwargs})
        self.assertEqual(expected, response.status_code, response.text)
        return response.json().get("thread_id")

    async def test_project_sessions_share_files_and_stop_on_missing_directory(self):
        project = await self.create_project()
        first = await self.new_thread("a", project_id=project)
        second = await self.new_thread("b", project_id=project)
        self.assertEqual(first, await self.new_thread("a", project_id=project))
        await self.new_thread("a", 409)
        self.assertEqual(422, (await self.client.patch(f"/api/chat/thread/{first}", json={"project_id": None})).status_code)
        path = f"/api/projects/{project}"
        changed = await self.client.patch(path, json={"name": "Renamed", "pinned": True})
        self.assertTrue(changed.json()["pinned"])
        self.assertEqual("projects/research", changed.json()["workdir_path"])
        self.assertEqual(422, (await self.client.patch(path, json={"workdir_path": "elsewhere", "name": "Moved"})).status_code)
        root = f"{WORKSPACE_PATH}/projects/research"
        data = {"thread_id": first}
        upload = await self.client.post("/api/workspace/upload", data=data, files={"file": ("report.md", b"hello")})
        self.assertEqual(f"{root}/report.md", upload.json()["path"])
        duplicate = await self.client.post("/api/workspace/upload", data=data, files={"file": ("report.md", b"other")})
        self.assertEqual(409, duplicate.status_code)
        self.session.commit()
        self.session.expunge_all()
        params = {"thread_id": second, "path": upload.json()["path"]}
        preview = await self.client.get("/api/workspace/file", params=params)
        self.assertEqual("hello", preview.json()["content"])
        self.assertEqual(b"hello", (await self.client.get("/api/workspace/download", params=params)).content)
        self.assertEqual(422, (await self.client.get("/api/workspace/tree", params=data | {"path": WORKSPACE_PATH})).status_code)
        folder = user_workspace("user-1") / "projects/research"
        moved = folder.rename(folder.with_name("moved"))
        check = f"/api/agent/threads/{first}/workdir"
        self.assertEqual(409, (await self.client.get(check)).status_code)
        self.assertEqual(409, (await self.client.get("/api/workspace/tree", params=data)).status_code)
        await self.new_thread("c", 409, project_id=project)
        history = await self.client.get("/api/chat/thread", params={"project_id": project})
        self.assertEqual({first, second}, {item["thread_id"] for item in history.json()["items"]})
        self.assertFalse(folder.exists())
        moved.rename(folder)
        self.assertEqual(204, (await self.client.get(check)).status_code)
        self.assertEqual(204, (await self.client.delete(path)).status_code)
        self.assertEqual(404, (await self.client.get(check)).status_code)
        self.assertEqual(b"hello", (folder / "report.md").read_bytes())

    async def test_direct_chats_have_separate_hidden_projects(self):
        roots = []
        for key in ("a", "b"):
            thread = await self.new_thread(key, workdir_naming_text="Analyze sales")
            tree = await self.client.get("/api/workspace/tree", params={"thread_id": thread})
            roots.append(tree.json()["root"])
            self.assertRegex(roots[-1], rf"^{WORKSPACE_PATH}/agents/tasks/\d{{4}}-\d{{2}}-\d{{2}}/analyze-sales-[0-9a-f]{{6}}")
        self.assertNotEqual(*roots)
        self.assertEqual([], (await self.client.get("/api/projects")).json())
        self.assertEqual(2, len((await self.client.get("/api/chat/thread?unassigned=true")).json()["items"]))

    async def test_rejects_cross_account_invalid_or_missing_directories(self):
        foreign = await self.projects.create("user-2", "Other", directory_mode="linked", workdir_path="other")
        await self.new_thread("a", 404, project_id=foreign.project_id)
        self.assertEqual(404, (await self.client.get(f"/api/chat/thread?project_id={foreign.project_id}")).status_code)
        root = user_workspace("user-1", create=True)
        (root / "link").symlink_to(user_workspace("user-2", create=True), target_is_directory=True)
        for path, status in [("../outside", 422), ("/etc", 422), ("link", 409), ("missing", 409)]:
            payload = {"request_id": "request", "name": "test", "workdir": {"mode": "linked", "path": path}}
            self.assertEqual(status, (await self.client.post("/api/projects", json=payload)).status_code)
        self.assertFalse((root / "missing").exists())
        self.assertEqual(0, self.session.query(AgentSession).count())

    async def test_archive_refuses_an_open_turn(self):
        project_id = await self.create_project()
        session = await self.agent_session(project_id=project_id)
        self.db.add(AgentTurn(agent_session_id=session.id))
        await self.db.flush()
        response = await self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(session.deleted_at)

    async def test_old_cursor_resumes_at_the_next_session_with_the_same_activity_time(self):
        now = datetime(2026, 11, 13, tzinfo=UTC)
        older, last_seen, newer = [await self.agent_session() for _ in range(3)]
        older.updated_at = last_seen.updated_at = newer.updated_at = now
        await self.db.flush()
        payload = {"version": 2, "activity_at": now.isoformat(), "conversation_id": last_seen.id, "pinned_at": None}
        cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            page = await client.get("/api/chat/thread", params={"cursor": cursor})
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

    async def test_project_archive_rolls_back_with_sessions(self):
        project_id = await self.create_project()
        session = await self.agent_session(project_id=project_id)
        self.session.commit()
        await project_service.delete_project(self.db, uid="user-1", project_id=project_id)
        self.assertIsNotNone(session.deleted_at)
        self.session.rollback()
        self.assertIsNone(session.deleted_at)
        self.assertEqual(project_id, session.project_id)


class ProjectMigrationTest(unittest.TestCase):
    def test_workdir_migration_requires_empty_tables_and_enforces_owner(self):
        path = PROJECT_ROOT / "migrate/versions/0045_project_workdir.py"
        spec = importlib.util.spec_from_file_location("project_workdir", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            sql = connection.exec_driver_sql
            sql("PRAGMA foreign_keys=ON")
            sql("CREATE TABLE project (uid TEXT, project_id VARCHAR(64))")
            sql("CREATE UNIQUE INDEX ix_project_project_id ON project(project_id)")
            sql("CREATE TABLE agent_session (uid TEXT, project_id VARCHAR(64), CONSTRAINT fk_conversation_project FOREIGN KEY(project_id) REFERENCES project(project_id) ON DELETE SET NULL)")
            migration.op = Operations(MigrationContext.configure(connection))
            with connection.begin_nested() as transaction:
                sql("INSERT INTO agent_session VALUES ('user-1', NULL)")
                with self.assertRaisesRegex(RuntimeError, "新数据库"):
                    migration.upgrade()
                self.assertEqual(1, sql("SELECT COUNT(*) FROM agent_session").scalar())
                transaction.rollback()
            migration.upgrade()
            with connection.begin_nested() as transaction:
                sql("INSERT INTO project (uid, project_id, workdir_path, directory_mode) VALUES ('alice','p','demo','linked')")
                sql("INSERT INTO agent_session(uid, project_id) VALUES ('alice','p')")
                for values in ("'bob','p'", "'alice',NULL"):
                    with self.assertRaises(sa.exc.IntegrityError):
                        sql(f"INSERT INTO agent_session(uid, project_id) VALUES ({values})")
                transaction.rollback()
            migration.downgrade()
            columns = sa.inspect(connection).get_columns("agent_session")
            self.assertTrue(next(c["nullable"] for c in columns if c["name"] == "project_id"))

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
