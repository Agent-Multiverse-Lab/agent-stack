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

from backend.agents.repositories import AgentSessionRepository
from backend.agents.services import session_service as thread_service
from backend.api.dependencies.auth import get_current_user
from backend.api.router.public_v1.agents import public_agents_router
from backend.api.router.workspace.projects import router as project_router
from backend.configs import config
from backend.database import get_db
from backend.database.models import AgentRun, AgentRunRequest, AgentSession, AgentSessionRelation, AgentTurn, Message, Project
from backend.database.repositories import ProjectRepository
from backend.service import attachment_service, mention_file_service, project_service, sandbox_service
from backend.workspace.bindings import WorkdirUnavailable, workspace_root_for
from test import PROJECT_ROOT
from test.support.sqlite import AsyncSessionAdapter


class ChatProjectsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = sa.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        for model in (Project, AgentSession, AgentTurn, AgentRun, AgentRunRequest, Message, AgentSessionRelation):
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

    async def test_managed_and_linked_folders_preserve_existing_files(self):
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
        managed = await project_service.create_project(self.db, uid="user-1", name="Managed", managed=True)
        self.assertTrue(managed["workdir_path"].startswith("projects/"))
        directory = home / managed["workdir_path"]
        self.assertTrue(directory.is_dir())
        (directory / "keep.txt").write_bytes(b"linked")
        candidates = await mention_file_service.search_files(
            self.db, uid="user-1", thread_id=None, project_id=managed["project_id"], query=".txt",
        )
        self.assertEqual([item.path for item in candidates], ["/workspace/keep.txt"])
        with self.assertRaises(LookupError):
            await mention_file_service.search_files(
                self.db, uid="user-2", thread_id=None, project_id=managed["project_id"], query="",
            )
        shared = await project_service.create_project(
            self.db, uid="user-1", name="Linked", workdir_path=managed["workdir_path"],
        )
        self.assertNotEqual(shared["project_id"], managed["project_id"])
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
        result = await thread_service.update_thread(
            self.db, uid="user-1", thread_id=old.thread_id, fields={"project_id"},
            title=None, metadata=None, project_id=managed["project_id"],
        )
        self.assertEqual(result["project_id"], managed["project_id"])
        self.assertIsNone(result["workdir_path"])
        self.assertEqual(await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=old.thread_id, path="/workspace/old.txt",
        ), legacy)
        await project_service.delete_project(self.db, uid="user-1", project_id=managed["project_id"])
        self.assertEqual((directory / "keep.txt").read_bytes(), b"linked")
        self.assertIsNone(old.deleted_at)
        self.assertIsNone(old.project_id)
        self.assertEqual((home / "old.txt").read_bytes(), b"legacy")

    async def test_reassign_tree_keeps_messages_and_original_directory(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        first, second = [await project_service.create_project(self.db, uid="user-1", name=name, managed=True)
                         for name in ("First", "Second")]
        parent, child = await self.agent_session(), await self.agent_session()
        parent.workdir_path = child.workdir_path = "agents/tasks/original"
        original = root / "workspaces/user-1" / parent.workdir_path
        original.mkdir(parents=True)
        (original / "result.txt").write_bytes(b"original")
        await self.agent_sessions.create_session_relation(
            uid="user-1", parent_agent_session=parent, child_agent_session=child, created_by_run_id="run-1",
        )
        message = Message(agent_session_id=parent.id, role="user", content="history")
        self.db.add(message)
        await self.db.flush()
        ids = (parent.id, child.id, message.id)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            base = "/api/v1/agents/sessions"
            for target in (first["project_id"], second["project_id"], None, first["project_id"]):
                response = await client.post(f"{base}/{parent.thread_id}", json={"project_id": target})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["project_id"], target)
                self.assertEqual((parent.project_id, child.project_id), (target, target))
                self.assertEqual((parent.workdir_path, child.workdir_path), ("agents/tasks/original",) * 2)
                for params, expected in [({}, True), ({"unassigned": True}, target is None),
                                         ({"project_id": first["project_id"]}, target == first["project_id"]),
                                         ({"project_id": second["project_id"]}, target == second["project_id"])]:
                    page = await client.get(base, params=params)
                    self.assertEqual([row["thread_id"] for row in page.json()["items"]], [parent.thread_id] if expected else [])
            await project_service.delete_project(self.db, uid="user-1", project_id=first["project_id"])
        self.session.expire_all()
        self.assertEqual((parent.id, child.id, message.id), ids)
        self.assertEqual(message.content, "history")
        for item in (parent, child):
            self.assertIsNone(item.project_id)
            self.assertIsNone(item.deleted_at)
        self.assertEqual(await sandbox_service.download_workspace_file(
            self.db, uid="user-1", thread_id=parent.thread_id, path="/workspace/result.txt",
        ), (b"original", "result.txt"))
        for project in (first, second):
            self.assertFalse((root / "workspaces/user-1" / project["workdir_path"] / "result.txt").exists())

    async def test_bound_project_waits_for_turn_then_archives_without_removing_files(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "save_dir", str(root)))
        project = await project_service.create_project(self.db, uid="user-1", name="Test", managed=True)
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
        project = await project_service.create_project(self.db, uid="user-1", name="Test", managed=True)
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
        agent_session = await self.agent_session()
        foreign = await self.projects.create("user-2", "Other user")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test") as client:
            self.assertEqual(422, (await client.post("/api/projects", json={"name": "  "})).status_code)
            created = await client.post("/api/projects", json={"name": "  Research  "})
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
            thread_path = f"/api/v1/agents/sessions/{agent_session.thread_id}"
            for fields in ({"project_id": foreign.project_id},):
                self.assertEqual(404, (await client.post(thread_path, json=fields)).status_code)
            for method in (client.put, client.delete):
                kwargs = {"json": {"name": "Stolen"}} if method == client.put else {}
                self.assertEqual(404, (await method(f"/api/projects/{foreign.project_id}", **kwargs)).status_code)
            self.assertEqual(404, (await client.get(f"/api/v1/agents/sessions?project_id={foreign.project_id}")).status_code)
            self.assertEqual(422, (await client.get("/api/v1/agents/sessions?project_id=   ")).status_code)
            bound = await client.post(thread_path, json={"project_id": project["project_id"], "pinned": True})
            self.assertEqual(project["project_id"], bound.json()["project_id"])
            self.assertTrue(bound.json()["pinned"])
            self.assertEqual([], (await client.get("/api/v1/agents/sessions?unassigned=true")).json()["items"])
            self.assertEqual(1, len((await client.get("/api/v1/agents/sessions?is_pinned=true")).json()["items"]))
            self.assertEqual(1, len((await client.get(f'/api/v1/agents/sessions?project_id={project["project_id"]}')).json()["items"]))
            # 未传归属字段时保持原值，显式 null 才移出。
            renamed = (await client.post(thread_path, json={"title": "Updated"})).json()
            self.assertEqual(project["project_id"], renamed["project_id"])
            removed = (await client.post(thread_path, json={"project_id": None, "pinned": False})).json()
            self.assertIsNone(removed["project_id"])
            self.assertFalse(removed["pinned"])
            await client.post(thread_path, json={"project_id": project["project_id"]})
            self.assertEqual(204, (await client.delete(path)).status_code)
            self.assertIsNone(agent_session.project_id)
            self.assertIsNone(agent_session.deleted_at)
            self.assertEqual(404, (await client.post(thread_path, json={"project_id": project["project_id"]})).status_code)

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

    async def test_soft_delete_and_detach_roll_back_together(self):
        project = await self.projects.create("user-1", "Rollback")
        agent_session = await self.agent_session(project_id=project.project_id)
        self.session.commit()
        await self.projects.soft_delete(project)
        self.assertIsNone(agent_session.project_id)
        self.session.rollback()
        self.assertIsNone(project.deleted_at)
        self.assertEqual(project.project_id, agent_session.project_id)

    async def test_creation_rejects_foreign_project_before_creating_thread(self):
        project = await self.projects.create("user-2", "Private")
        with patch.object(thread_service, "UserRepository") as users:
            users.return_value.get_by_uid = AsyncMock(return_value=SimpleNamespace(uid="user-1"))
            with self.assertRaises(LookupError):
                await thread_service.create_thread(self.db, uid="user-1", agent_id="leader", title=None, metadata=None, project_id=project.project_id)
        self.assertEqual(0, self.session.query(AgentSession).count())


class ProjectMigrationTest(unittest.TestCase):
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
