"""在隔离的 SQLite 事务和真实 HTTP 路由中检验部门授权。"""

import importlib
import secrets
import unittest

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.middleware.auth import AuthMiddleware
from backend.api.router import api_router
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import (
    Department,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeFile,
    KnowledgeFolder,
    KnowledgeIdentity,
    User,
)
from backend.services.identity_service.auth import create_access_token
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

ROOT = "/api/admin/departments"
CHOICES = "/api/knowledge/departments"
BASE = "/api/knowledge/knowledge-bases"
MEMBERS = ROOT + "/2/members"
ADMIN = {"is_department_admin": True}
MEMBER = {"is_department_admin": False}


def share(department):
    scope = {"access_level": "department", "department_ids": [department]}
    return {"version": 2, "read_scope": scope, "manage_scope": scope}


class MigrationTests(unittest.TestCase):
    def test_legacy_members_and_unassigned_references_keep_distinct_ids(self):
        revision = importlib.import_module("migrate.versions.0071_departments")
        self.assertEqual(revision.down_revision, "0061_parity_merge")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE knowledge_identity (department_id INTEGER)")
            KnowledgeBase.__table__.create(db)
            db.exec_driver_sql("INSERT INTO knowledge_identity VALUES (NULL), (2), (2), (6)")
            self.assertEqual([row["id"] for row in revision._legacy_rows(db)], [1, 2, 6])
            config = share(2)
            config["manage_scope"]["department_ids"] = ["4"]
            config["read_scope"] = {"access_level": "global"}
            db.execute(KnowledgeBase.__table__.insert().values(
                kb_id="old", uid="owner", name="Old", settings={"_share": config},
            ))
            rows = revision._legacy_rows(db)
            self.assertEqual([(r["id"], r["is_active"]) for r in rows], [(1, True), (2, True), (4, False), (6, True)])
            db.exec_driver_sql("INSERT INTO knowledge_identity VALUES (-1)")
            with self.assertRaises(RuntimeError):
                revision._legacy_rows(db)


class DepartmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        configure_test_auth(self, admin_emails="site@example.com,reserved@example.com")
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        models = (User, Department, KnowledgeIdentity, KnowledgeBase, KnowledgeFile, KnowledgeFolder, KnowledgeChunk)
        User.metadata.create_all(self.engine, tables=[model.__table__ for model in models])
        self.tokens = {}
        with Session(self.engine) as db, db.begin():
            for number, uid in enumerate(("site", "owner", "reader", "inactive", "staff"), start=1):
                email = f"{uid}@example.com"
                db.add(User(id=number, uid=uid, email=email, password_hash="unused", is_active=uid != "inactive"))
                self.tokens[uid] = create_access_token(number, uid, email, password_hash="unused")
            db.add(Department(id=1, name="默认部门"))
            db.flush()
            db.add(KnowledgeIdentity(uid="owner", role="admin"))
            db.add(KnowledgeBase(kb_id="docs", name="Docs", uid="owner", settings={"_managed": True}))
            db.add(KnowledgeBase(kb_id="mine", name="Mine", uid="staff", settings={"_managed": True}))

        async def session():
            with Session(self.engine, expire_on_commit=False) as db:
                yield AsyncSessionAdapter(db)

        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = session
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))
        self.login("site")
        result = await self.client.post(ROOT, json={"name": "  研发  ", "admin_email": "staff@example.com"})
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(result.json(), {"id": 2, "name": "研发"})

    def login(self, uid):
        self.client.headers["Authorization"] = "Bearer " + self.tokens[uid]

    async def test_directory_and_system_permissions(self):
        for uid, status in (("owner", 403), ("reader", 403), ("staff", 403), ("inactive", 401)):
            self.login(uid)
            self.assertEqual((await self.client.get(ROOT)).status_code, status)
            self.assertEqual((await self.client.get(MEMBERS)).status_code, status)
            self.assertEqual((await self.client.delete(ROOT + "/2")).status_code, status)
            self.assertEqual((await self.client.post(MEMBERS + "/3", json=ADMIN)).status_code, status)
        self.login("site")
        self.assertEqual((await self.client.get(CHOICES)).status_code, 403)
        self.assertEqual((await self.client.delete(ROOT + "/1")).status_code, 409)
        self.assertEqual((await self.client.delete(ROOT + "/2")).status_code, 409)
        self.assertEqual((await self.client.put(ROOT + "/2", json={"name": "默认部门"})).status_code, 409)
        self.assertEqual((await self.client.put(ROOT + "/2", json={"name": "产品", "description": "工作组"})).status_code, 204)
        row = (await self.client.get(ROOT)).json()[1]
        self.assertEqual((row["name"], row["description"], row["user_count"]), ("产品", "工作组", 1))
        self.login("staff")
        self.assertEqual((await self.client.get(CHOICES)).json()[0], {"id": 2, "name": "产品"})

    async def test_atomic_creation_and_login(self):
        password = " " + secrets.token_urlsafe(16) + " "
        payload = {"name": "市场", "admin_email": "new@example.com", "admin_password": password}
        for change, status in (
            ({"admin_email": "reader@example.com"}, 409),
            ({"admin_email": "reserved@example.com"}, 409),
            ({"admin_email": "staff@example.com", "admin_password": None}, 409),
            ({"admin_email": "inactive@example.com", "admin_password": None}, 409),
            ({"admin_password": None}, 404),
            ({"name": "   "}, 422),
            ({"name": "研发"}, 409),
            ({"role": "superadmin"}, 422),
            ({"admin_password": "short"}, 422),
        ):
            result = await self.client.post(ROOT, json={**payload, **change})
            self.assertEqual(result.status_code, status, result.text)
            self.assertNotIn(password, result.text)
            self.assertNotIn("short", result.text)
        self.assertEqual(len((await self.client.get(ROOT)).json()), 2)
        with Session(self.engine) as db:
            self.assertIsNone(db.scalar(select(User.id).where(User.email == payload["admin_email"])))
        created = await self.client.post(ROOT, json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        login = await self.client.post("/api/auth/login", json={"email": payload["admin_email"], "password": password})
        self.assertEqual(login.status_code, 200)
        self.assertFalse(login.json()["user"]["is_admin"])
        self.client.headers["Authorization"] = "Bearer " + login.json()["access_token"]
        self.assertEqual((await self.client.get(CHOICES)).status_code, 200)
        self.assertEqual((await self.client.get(ROOT)).status_code, 403)

    async def test_account_disable_cannot_be_bypassed_by_department_admin(self):
        self.assertEqual((await self.client.patch("/api/admin/users/5", json={"is_active": False})).status_code, 200)
        self.login("staff")
        self.assertEqual((await self.client.get(CHOICES)).status_code, 401)
        self.login("site")
        self.assertFalse((await self.client.get(MEMBERS)).json()["items"][0]["is_active"])
        self.assertEqual((await self.client.patch(MEMBERS + "/5", json=MEMBER)).status_code, 204)
        self.assertEqual((await self.client.patch(MEMBERS + "/5", json=ADMIN)).status_code, 409)
        self.assertEqual((await self.client.patch("/api/admin/users/5", json={"is_active": True})).status_code, 200)
        self.login("staff")
        self.assertEqual((await self.client.get(CHOICES)).status_code, 403)

    async def test_membership_and_live_knowledge_grants(self):
        available = (await self.client.get(MEMBERS, params={"available": True, "q": "reader@"})).json()
        self.assertEqual([row["uid"] for row in available["items"]], ["reader"])
        self.assertNotIn("password_hash", available["items"][0])
        self.assertEqual((await self.client.post(MEMBERS + "/4", json=ADMIN)).status_code, 409)
        self.assertEqual((await self.client.post(MEMBERS + "/3", json=MEMBER)).status_code, 204)
        self.assertEqual((await self.client.post(ROOT + "/1/members/3", json=ADMIN)).status_code, 409)
        self.assertEqual((await self.client.delete(ROOT + "/1/members/3")).status_code, 404)
        self.assertEqual((await self.client.get(MEMBERS, params={"page_size": 1})).json()["total"], 2)
        self.login("owner")
        with Session(self.engine) as db, db.begin():
            db.add(KnowledgeBase(kb_id="personal", name="Personal", uid="owner", settings={}))
            db.get(KnowledgeBase, "docs").settings = {"_managed": True, "_connection": "secret"}
        owned = (await self.client.get("/api/knowledge/bases")).json()
        self.assertEqual({row["kb_id"]: row["is_managed"] for row in owned}, {"docs": True, "personal": False})
        self.assertTrue(all(row["settings"] == {} for row in owned))
        for invalid in (0, 99, 2**32, True):
            result = await self.client.put(BASE + "/docs", json={"name": "Docs", "share_config": share(invalid)})
            self.assertEqual(result.status_code, 422, result.text)
        saved = await self.client.put(BASE + "/docs", json={"name": "Docs", "share_config": share(2)})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.login("reader")
        available = await self.client.get(BASE + "/accessible")
        [entry] = available.json()["knowledge_bases"]
        self.assertEqual((entry["kb_id"], entry["name"]), ("docs", "Docs"))
        self.assertEqual(set(entry), {
            "kb_id", "name", "description", "created_by", "kb_type", "supports_documents", "supports_document_read",
        })
        self.assertEqual((await self.client.get(BASE + "/docs")).status_code, 403)
        self.login("site")
        self.assertEqual((await self.client.patch(MEMBERS + "/3", json=ADMIN)).status_code, 204)
        self.login("reader")
        self.assertTrue((await self.client.get(BASE + "/docs")).json()["can_manage"])
        self.login("site")
        self.assertEqual((await self.client.patch(MEMBERS + "/3", json=MEMBER)).status_code, 204)
        self.login("reader")
        self.assertEqual((await self.client.get(BASE + "/docs")).status_code, 403)
        self.login("site")
        self.assertEqual((await self.client.delete(MEMBERS + "/3")).status_code, 204)
        self.login("reader")
        self.assertEqual((await self.client.get(BASE + "/accessible")).json()["knowledge_bases"], [])

    async def test_disabling_revokes_roles_and_deletion_checks_both_scopes(self):
        self.login("owner")
        config = share(2)
        config["read_scope"] = {"access_level": "global"}
        payload = {"name": "Docs", "share_config": config}
        self.assertEqual((await self.client.put(BASE + "/docs", json=payload)).status_code, 200)
        self.login("site")
        self.assertEqual((await self.client.get(ROOT)).json()[1]["knowledge_count"], 1)
        self.assertEqual((await self.client.post(MEMBERS + "/2", json=MEMBER)).status_code, 204)
        for active in (False, True, False):
            self.login("site")
            self.assertEqual((await self.client.patch(ROOT + "/2", json={"is_active": active})).status_code, 204)
            self.login("staff")
            self.assertEqual((await self.client.get(CHOICES)).status_code, 200 if active else 403)
            self.assertEqual((await self.client.get("/api/knowledge/bases/mine")).status_code, 200 if active else 403)
            self.assertEqual((await self.client.get(BASE + "/docs")).status_code, 200 if active else 403)
        self.login("owner")
        self.assertEqual((await self.client.get(CHOICES)).json(), [{"id": 1, "name": "默认部门"}])
        self.assertEqual((await self.client.put(BASE + "/docs", json=payload)).status_code, 422)
        self.login("site")
        self.assertEqual((await self.client.post(MEMBERS + "/3", json=MEMBER)).status_code, 409)
        self.assertEqual((await self.client.delete(MEMBERS + "/5")).status_code, 204)
        self.assertEqual((await self.client.delete(MEMBERS + "/2")).status_code, 204)
        self.assertEqual((await self.client.delete(ROOT + "/2")).status_code, 409)
        self.login("owner")
        self.assertEqual((await self.client.put(BASE + "/docs", json={"name": "Docs", "share_config": None})).status_code, 200)
        self.login("site")
        self.assertEqual((await self.client.delete(ROOT + "/2")).status_code, 204)
        with Session(self.engine) as db:
            self.assertIsNone(db.get(Department, 2))
            self.assertEqual(db.get(KnowledgeIdentity, "owner").role, "admin")
            self.assertFalse(db.get(KnowledgeIdentity, "staff").is_department_admin)
