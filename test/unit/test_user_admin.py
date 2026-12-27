"""用内存 SQLite 和独立 HTTP 请求验证管理员的用户管理边界。"""

import secrets
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.middleware.auth import AuthMiddleware
from backend.api.router.identity.auth import router as auth_router
from backend.api.router.identity.user_admin import router
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.services.identity_service.auth import create_access_token, hash_password
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/admin/users"
PUBLIC_FIELDS = {"id", "uid", "email", "is_active", "is_admin"}


class UserAdminTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "admin_emails", "owner@example.com, ADMIN@example.com "))
        self.enterContext(patch.object(config, "jwt_secret", secrets.token_hex(32)))
        self.enterContext(patch.object(config, "jwt_expire_minutes", 10))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        User.__table__.create(engine)
        self.password = secrets.token_urlsafe()
        password_hash = hash_password(self.password)
        self.headers = {}
        with Session(engine) as session, session.begin():
            for user_id, name, uid in (
                (1, "owner", "uid-1"),
                (2, "admin", "uid-2"),
                (3, "member", "uid_3"),
                (4, "former", "uid%4"),
            ):
                email = f"{name}@example.com"
                session.add(User(id=user_id, uid=uid, email=email, password_hash=password_hash, is_active=user_id != 4))
                token = create_access_token(user_id, uid, email, password_hash=password_hash)
                self.headers[user_id] = {"Authorization": f"Bearer {token}"}
        self.admin = self.headers[1]

        async def database():
            with Session(engine, expire_on_commit=False) as session:
                yield AsyncSessionAdapter(session)
                session.commit()

        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(router, prefix="/api")
        app.include_router(auth_router, prefix="/api")
        app.dependency_overrides[get_db] = database
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))

    async def test_both_endpoints_require_an_active_administrator(self):
        for actor, status in ((None, 401), (3, 403), (4, 401)):
            with self.subTest(actor=actor):
                headers = self.headers.get(actor)
                self.assertEqual((await self.client.get(PATH, headers=headers)).status_code, status)
                response = await self.client.patch(f"{PATH}/3", headers=headers, json={"is_active": False})
                self.assertEqual(response.status_code, status)

    async def test_listing_filters_before_pagination_and_returns_public_fields_only(self):
        for params, ids, total in (
            ({}, [4, 3, 2, 1], 4),
            ({"page": 2, "page_size": 2}, [2, 1], 4),
            ({"q": "BER@EX"}, [3], 1),
            ({"q": "  member@example.com  "}, [3], 1),
            ({"q": "UID_"}, [3], 1),
            ({"q": "%"}, [4], 1),
            ({"is_active": False}, [4], 1),
            ({"q": "uid", "is_active": True, "page_size": 1, "page": 2}, [2], 3),
            ({"q": "unknown"}, [], 0),
        ):
            with self.subTest(params=params):
                response = await self.client.get(PATH, params=params, headers=self.admin)
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data["total"], total)
                self.assertEqual([item["id"] for item in data["items"]], ids)
                for item in data["items"]:
                    self.assertEqual(set(item), PUBLIC_FIELDS)
                    self.assertEqual(item["is_admin"], item["id"] in (1, 2))
                    self.assertEqual(item["is_active"], item["id"] != 4)

    async def test_protects_self_and_other_admins(self):
        for user_id in (1, 2):
            for active in (False, True):
                response = await self.client.patch(f"{PATH}/{user_id}", headers=self.admin, json={"is_active": active})
                self.assertEqual(response.status_code, 403)
            self.assertEqual((await self.client.get(PATH, headers=self.headers[user_id])).status_code, 200)

    async def test_idempotent_status_change_controls_login_and_existing_session(self):
        login = {"email": "member@example.com", "password": self.password}
        for active in (False, False, True):
            response = await self.client.patch(f"{PATH}/3", headers=self.admin, json={"is_active": active})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {
                "id": 3, "uid": "uid_3", "email": login["email"], "is_active": active, "is_admin": False,
            })
            me = await self.client.get("/api/auth/me", headers=self.headers[3])
            self.assertEqual(me.status_code, 200 if active else 401)
            sign_in = await self.client.post("/api/auth/login", json=login)
            self.assertEqual(sign_in.status_code, 200 if active else 403)

    async def test_invalid_parameters_and_unknown_user(self):
        for params in ({"page": 0}, {"page_size": 0}, {"page_size": 101}, {"is_active": "invalid"}, {"q": "a" * 256}, {"q": "\x00"}):
            response = await self.client.get(PATH, params=params, headers=self.admin)
            self.assertEqual(response.status_code, 422)
        for payload in ({}, {"is_active": "false"}, {"is_active": 0}, {"is_active": False, "is_admin": True}):
            response = await self.client.patch(f"{PATH}/3", headers=self.admin, json=payload)
            self.assertEqual(response.status_code, 422)
        for user_id, status in ((0, 422), (999, 404)):
            response = await self.client.patch(f"{PATH}/{user_id}", headers=self.admin, json={"is_active": False})
            self.assertEqual(response.status_code, status)
        self.assertEqual((await self.client.get("/api/auth/me", headers=self.headers[3])).status_code, 200)
