"""账号服务与 HTTP 的身份校验、错误映射和登录态。"""

import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.middleware.auth import AuthMiddleware
from backend.api.router.identity.auth import router
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.services import identity_service
from test.support.sqlite import AsyncSessionAdapter


class IdentityServiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "jwt_secret", "identity-service-test-only"))
        self.enterContext(patch.object(config, "admin_emails", "Admin@example.com"))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        User.__table__.create(engine)
        self.db = AsyncSessionAdapter(self.enterContext(Session(engine, expire_on_commit=False)))

        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(router)
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test"))
        self.credentials = {"email": "ADMIN@example.com", "password": "example-password"}

    async def test_register_login_and_disable_account(self):
        created = await self.client.post("/auth/register", json=self.credentials)
        self.assertEqual(created.status_code, 201)
        profile = created.json()
        self.assertEqual(profile["email"], "admin@example.com")
        self.assertTrue(profile["is_admin"])
        self.assertNotIn("password_hash", profile)
        user = await identity_service.get_user_by_uid(self.db, profile["uid"])
        self.assertNotEqual(user.password_hash, self.credentials["password"])
        duplicate = await self.client.post("/auth/register", json=self.credentials)
        self.assertEqual(duplicate.status_code, 409)

        login = await self.client.post("/auth/login", json=self.credentials)
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["user"], profile)
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        self.assertEqual((await self.client.get("/auth/me", headers=headers)).json(), profile)

        user.is_active = False
        await self.db.commit()
        self.assertEqual((await self.client.get("/auth/me", headers=headers)).status_code, 401)
        self.assertEqual((await self.client.post("/auth/login", json=self.credentials)).status_code, 403)

    async def test_authentication_errors_remain_http_401(self):
        await identity_service.register_user(self.db, **self.credentials)
        wrong = await self.client.post("/auth/login", json={**self.credentials, "password": "incorrect"})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json(), {"detail": "Invalid email or password."})
        invalid = await self.client.get("/auth/me", headers={"Authorization": "Bearer invalid"})
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(invalid.json(), {"detail": "Access token is invalid or expired."})
