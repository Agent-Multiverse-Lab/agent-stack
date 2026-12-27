"""经实际路由、JWT 中间件和 SQLite 验证密钥管理与调用。"""

import secrets
import unittest
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from backend.api.main import app as application
from backend.api.middleware import AuthMiddleware
from backend.api.router import api_router
from backend.configs import config
from backend.infrastructure.database import Agent, User, get_db
from backend.infrastructure.database.models import Department, KnowledgeBase, KnowledgeIdentity, PersonalApiKey
from backend.services.identity_service.auth import create_access_token
from test.support.sqlite import AsyncSessionAdapter

KEYS = "/api/auth/me/api-keys"
AGENTS = "/api/v1/agents/"
BASES = "/api/v1/knowledge/tools/list_kbs"
QUERY = "/api/v1/knowledge/tools/query_kb"
METADATA = {"id", "name", "key_prefix", "access_level", "is_enabled", "created_at", "expires_at", "last_used_at"}


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


class PersonalKeyTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "jwt_secret", secrets.token_hex(32)))
        self.enterContext(patch.object(config, "admin_emails", "owner@example.com"))
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        for model in (User, Agent, Department, KnowledgeIdentity, KnowledgeBase):
            model.__table__.create(self.engine)
        self.migration = import_module("migrate.versions.0067_personal_api_keys")
        with self.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            self.migration.upgrade()

        self.tokens = {}
        with Session(self.engine) as db, db.begin():
            for number, uid in enumerate(["owner", "member"], 1):
                email = f"{uid}@example.com"
                password_hash = secrets.token_hex()
                db.add(User(id=number, uid=uid, email=email, password_hash=password_hash))
                self.tokens[uid] = bearer(create_access_token(number, uid, email, password_hash=password_hash))
            db.add_all([
                Agent(slug="visible", name="公开", backend_id="offline", internal_only=False),
                Agent(slug="internal", name="内部", backend_id="offline"),
                Agent(slug="off", name="已停用", backend_id="offline", internal_only=False, enabled=False),
                KnowledgeIdentity(uid="owner", role="superadmin"),
                KnowledgeBase(uid="owner", kb_id="one", name="手册", settings={"kb_type": "dify"}),
                KnowledgeBase(uid="owner", kb_id="managed", name="受管", settings={"_managed": True}),
                KnowledgeBase(uid="owner", kb_id="off", name="停用", status="inactive"),
                KnowledgeBase(uid="member", kb_id="other", name="其他用户"),
            ])
        self.owner = self.tokens["owner"]
        self.member = self.tokens["member"]
        self.payload = {"request_id": str(uuid4()), "name": "  集成  ", "access_level": "agents"}

        async def database():
            with Session(self.engine, expire_on_commit=False) as db:
                yield AsyncSessionAdapter(db)

        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = database
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))

    async def issue(self, headers=None, **values):
        response = await self.client.post(KEYS, headers=headers or self.owner, json={**self.payload, **values})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = response.json()
        self.assertEqual(set(body), {"api_key", "secret"})
        self.assertEqual(set(body["api_key"]), METADATA)
        return body["api_key"], body["secret"]

    async def test_issue_once_use_and_permanent_revocation(self):
        item, secret = await self.issue()
        self.assertEqual(item["name"], "集成")
        self.assertTrue(secret.startswith("amk_"))
        self.assertEqual(item["key_prefix"], secret[:12])
        self.assertIsNone(item["last_used_at"])
        path = f"{KEYS}/{item['id']}"
        with Session(self.engine) as db:
            row = db.get(PersonalApiKey, item["id"])
            self.assertEqual(row.key_hash, sha256(secret.encode()).hexdigest())
            self.assertNotIn(secret, repr(vars(row)))

        for headers in (None, bearer(secret + "x"), {"Authorization": secret}):
            self.assertEqual((await self.client.get(AGENTS, headers=headers)).status_code, 401)
        self.assertEqual((await self.client.get(BASES, headers=bearer(secret))).status_code, 403)
        self.assertEqual((await self.client.get(KEYS, headers=self.owner)).json(), [item])
        agents = await self.client.get(AGENTS, headers=bearer(secret))
        self.assertEqual([entry["id"] for entry in agents.json()], ["visible"])
        listed = (await self.client.get(KEYS, headers=self.owner)).json()
        self.assertIsNotNone(listed[0]["last_used_at"])
        self.assertEqual(set(listed[0]), METADATA)
        self.assertNotIn(secret, str(listed))

        for enabled in (False, True):
            changed = await self.client.patch(path, headers=self.owner, json={"is_enabled": enabled})
            self.assertEqual(set(changed.json()), METADATA)
            self.assertEqual(changed.json()["is_enabled"], enabled)
            self.assertEqual((await self.client.get(AGENTS, headers=bearer(secret))).status_code, 200 if enabled else 401)

        for revoked in (False, True):
            if revoked:
                self.assertEqual((await self.client.delete(path, headers=self.owner)).status_code, 204)
            replay = await self.client.post(KEYS, headers=self.owner, json=self.payload)
            self.assertEqual(replay.status_code, 409)
            self.assertNotIn(secret, replay.text)
        self.assertEqual((await self.client.get(AGENTS, headers=bearer(secret))).status_code, 401)
        self.assertEqual((await self.client.get(KEYS, headers=self.owner)).json(), [])
        self.assertEqual((await self.client.patch(path, headers=self.owner, json={"is_enabled": True})).status_code, 404)
        with Session(self.engine) as db:
            self.assertIsNotNone(db.get(PersonalApiKey, item["id"]).revoked_at)

    async def test_scope_and_knowledge_visibility(self):
        item, secret = await self.issue()
        headers = bearer(secret)
        changed = await self.client.patch(f"{KEYS}/{item['id']}", headers=self.owner, json={"access_level": "knowledge"})
        self.assertEqual(changed.json()["access_level"], "knowledge")
        self.assertEqual((await self.client.get(AGENTS, headers=headers)).status_code, 403)
        self.assertEqual((await self.client.get(BASES, headers=headers)).json(), [{"kb_id": "one", "name": "手册"}])
        with patch("backend.services.knowledge_service.connectors.query") as connector:
            connector.return_value = [{
                "content": "发布说明", "score": 0.9, "metadata": {"file_id": "doc", "file_name": "版本", "private": "内部"},
            }]
            for kb_id in ("other", "managed", "off", "missing"):
                response = await self.client.post(QUERY, headers=headers, json={"kb_id": kb_id, "query": "版本"})
                self.assertEqual(response.status_code, 404)
            connector.assert_not_awaited()
            body = {"kb_id": "one", "query": "版本"}
            response = await self.client.post(QUERY, headers=headers, json=body)
            self.assertEqual(response.json(), {"kb_id": "one", "hits": [
                {"file_id": "doc", "file_name": "版本", "content": "发布说明", "score": 0.9},
            ]})
            for extra in ({"uid": "member"}, {"options": {}}, {"limit": 21}):
                invalid = await self.client.post(QUERY, headers=headers, json={**body, **extra})
                self.assertEqual(invalid.status_code, 422)
            connector.side_effect = ValueError("private connector settings")
            failed = await self.client.post(QUERY, headers=headers, json=body)
            self.assertEqual(failed.status_code, 422)
            self.assertNotIn("private connector settings", failed.text)

    async def test_no_management_or_account_access_even_for_an_administrator_key(self):
        item, secret = await self.issue()
        for method, path in (
            ("GET", "/api/auth/me"), ("POST", "/api/auth/me/password"), ("POST", "/api/auth/login"),
            ("GET", KEYS), ("POST", KEYS), ("PATCH", f"{KEYS}/{item['id']}"), ("DELETE", f"{KEYS}/{item['id']}"),
            ("GET", "/api/admin/users"), ("PATCH", "/api/admin/users/2"), ("GET", "/api/models/providers"),
            ("GET", "/api/agent"), ("GET", "/api/agent/settings/cooperation"),
            ("GET", AGENTS + "sessions"), ("POST", AGENTS + "sessions"), ("GET", AGENTS + "files"),
            ("POST", AGENTS), ("GET", QUERY), ("POST", BASES), ("POST", "/api/knowledge/bases"),
        ):
            with self.subTest(path=path, method=method):
                response = await self.client.request(method, path, headers=bearer(secret))
                self.assertEqual(response.status_code, 403)
        mixed = [*self.owner.items(), *bearer(secret).items()]
        self.assertEqual((await self.client.get(KEYS, headers=mixed)).status_code, 401)
        self.assertEqual((await self.client.get("/api/admin/users", headers=self.owner)).status_code, 200)
        self.assertFalse(application.swagger_ui_parameters["persistAuthorization"])
        paths = application.openapi()["paths"]
        scopes = {
            (method, path): operation["x-personal-key-access"]
            for path, resource in paths.items() for method, operation in resource.items()
            if {"PersonalApiKey": []} in operation.get("security", [])
        }
        self.assertEqual(scopes, {("get", AGENTS): "agents", ("get", BASES): "knowledge", ("post", QUERY): "knowledge"})

    async def test_ownership_and_input_constraints(self):
        self.assertEqual((await self.client.get(KEYS)).status_code, 401)
        for extra in (
            {"name": "  "}, {"name": "a" * 81}, {"name": "a\0b"}, {"request_id": "bad"},
            {"access_level": "full"}, {"user_id": 2}, {"app_id": "app"}, {"is_enabled": True},
            {"expires_at": "2000-01-01T00:00:00Z"}, {"expires_at": "2035-01-01T00:00:00"},
        ):
            response = await self.client.post(KEYS, headers=self.owner, json={**self.payload, **extra})
            self.assertEqual(response.status_code, 422)
        item, secret = await self.issue(self.member)
        self.assertEqual((await self.client.get(KEYS, headers=self.owner)).json(), [])
        other, other_secret = await self.issue()
        self.assertNotEqual(secret, other_secret)
        self.assertNotEqual(item["id"], other["id"])
        path = f"{KEYS}/{item['id']}"
        for extra in ({"is_enabled": 1}, {"access_level": "full"}, {"uid": "owner"}, {"expires_at": None}, {}):
            self.assertEqual((await self.client.patch(path, headers=self.member, json=extra)).status_code, 422)
        self.assertEqual((await self.client.patch(path, headers=self.owner, json={"is_enabled": False})).status_code, 404)
        self.assertEqual((await self.client.delete(path, headers=self.owner)).status_code, 404)
        self.assertEqual((await self.client.get(AGENTS, headers=bearer(secret))).status_code, 200)

    async def test_expiration_account_disable_and_password_change(self):
        future = datetime.now(UTC) + timedelta(days=1)
        item, secret = await self.issue(self.member, expires_at=future.isoformat())
        for active in (False, True):
            response = await self.client.patch("/api/admin/users/2", headers=self.owner, json={"is_active": active})
            self.assertEqual(response.status_code, 200)
            self.assertEqual((await self.client.get(AGENTS, headers=bearer(secret))).status_code, 200 if active else 401)
        with Session(self.engine) as db, db.begin():
            db.get(PersonalApiKey, item["id"]).expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.assertEqual((await self.client.get(AGENTS, headers=bearer(secret))).status_code, 401)
        _, second = await self.issue(self.member, request_id=str(uuid4()))
        with Session(self.engine) as db, db.begin():
            db.get(User, 2).password_hash = secrets.token_hex()
        self.assertEqual((await self.client.get(AGENTS, headers=bearer(second))).status_code, 401)

    async def test_migration_reentry_and_downgrade(self):
        await self.issue()
        self.assertEqual(self.migration.down_revision, "0061_parity_merge")
        with self.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            self.migration.upgrade()
            self.assertEqual(connection.exec_driver_sql("SELECT count(*) FROM personal_api_key").scalar(), 1)
            self.migration.downgrade()
            self.assertFalse(inspect(connection).has_table("personal_api_key"))
            self.assertTrue(inspect(connection).has_table("user"))
