"""通过注册、登录和独立的数据库会话验证账号、改密和令牌失效。"""

import unittest

import httpx
import jwt
from fastapi import FastAPI
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from backend.api.middleware.auth import AuthMiddleware
from backend.api.router.identity.auth import router
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.services import identity_service
from backend.services.identity_service.auth import decode_access_token, get_jwt_key, verify_password
from backend.services.identity_service.repository import UserRepository
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

ME = "/api/auth/me"
PASSWORD = f"{ME}/password"
EMAIL = "member@example.com"
OLD = "old-example-password"
NEW = " new-example-password "
CHANGE = {"current_password": OLD, "new_password": NEW}


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        configure_test_auth(self, admin_emails=" Admin@example.com ")
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        User.__table__.create(self.engine)

        async def database():
            with Session(self.engine) as session:
                yield AsyncSessionAdapter(session)

        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = database
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))
        self.user = await self.register(EMAIL)
        self.headers = await self.login(EMAIL)

    async def register(self, email):
        response = await self.client.post("/api/auth/register", json={"email": email, "password": OLD})
        self.assertEqual(response.status_code, 201)
        return response.json()

    async def login(self, email, password=OLD):
        response = await self.client.post("/api/auth/login", json={"email": email, "password": password})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["email"], email)
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    async def test_registration_normalizes_admin_and_rejects_duplicates(self):
        profile = await self.register("ADMIN@example.com")
        self.assertEqual(profile["email"], "admin@example.com")
        self.assertTrue(profile["is_admin"])
        self.assertFalse(self.user["is_admin"])
        self.assertNotIn("password_hash", profile)
        with Session(self.engine) as session:
            user = await identity_service.get_user_by_uid(AsyncSessionAdapter(session), profile["uid"])
            stored = user.password_hash
            self.assertNotEqual(stored, OLD)
            self.assertTrue(verify_password(OLD, stored))
        duplicate = await self.client.post("/api/auth/register", json={"email": profile["email"], "password": OLD})
        self.assertEqual(duplicate.status_code, 409)
        login = await self.client.post("/api/auth/login", json={"email": profile["email"], "password": OLD})
        self.assertEqual(login.json()["user"], profile)
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        self.assertEqual((await self.client.get(ME, headers=headers)).json(), profile)

    async def test_change_revokes_all_my_tokens_and_preserves_other_account(self):
        config.jwt_expire_minutes = 30
        second = await self.login(EMAIL)
        self.assertNotEqual(self.headers, second)
        other = await self.register("other@example.com")
        other_headers = await self.login(other["email"])
        response = await self.client.post(PASSWORD, headers=self.headers, json=CHANGE)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        for headers in (self.headers, second):
            self.assertEqual((await self.client.get(ME, headers=headers)).status_code, 401)
        for password in (OLD, NEW.strip()):
            failed = await self.client.post("/api/auth/login", json={"email": EMAIL, "password": password})
            self.assertEqual(failed.status_code, 401)

        renewed = await self.login(EMAIL, NEW)
        profile = await self.client.get(ME, headers=renewed)
        self.assertEqual(profile.json(), self.user)
        self.assertTrue(profile.json()["created_at"])
        self.assertNotIn("password_hash", profile.json())
        self.assertEqual((await self.client.get(ME, headers=other_headers)).json(), other)
        await self.login(other["email"])
        with Session(self.engine) as session:
            stored = session.get(User, self.user["id"]).password_hash
            self.assertNotEqual(stored, NEW)
            self.assertTrue(verify_password(NEW, stored))
            self.assertNotIn(stored, str(decode_access_token(renewed["Authorization"].split()[1])))

    async def test_invalid_input_never_echoes_passwords_or_changes_credentials(self):
        for payload, expected in (
            ({"new_password": NEW}, 422),
            ({"current_password": OLD}, 422),
            (dict(CHANGE, uid="someone-else"), 422),
            (dict(CHANGE, current_password="wrong-example"), 400),
            (dict(CHANGE, current_password="short"), 422),
            (dict(CHANGE, current_password="x" * 129), 422),
            (dict(CHANGE, new_password=OLD), 422),
            (dict(CHANGE, new_password="short"), 422),
            (dict(CHANGE, new_password="x" * 129), 422),
            (dict(CHANGE, new_password=" " * 10), 422),
        ):
            with self.subTest(fields=list(payload), expected=expected):
                response = await self.client.post(PASSWORD, headers=self.headers, json=payload)
                self.assertEqual(response.status_code, expected)
                for value in payload.values():
                    self.assertNotIn(value, response.text)
        self.assertEqual((await self.client.get(ME, headers=self.headers)).status_code, 200)
        await self.login(EMAIL)

    async def test_rejects_missing_legacy_expired_and_mismatched_identity(self):
        invalid = await self.client.get(ME, headers={"Authorization": "Bearer invalid"})
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(invalid.json(), {"detail": "Access token is invalid or expired."})
        wrong = await self.client.post("/api/auth/login", json={"email": EMAIL, "password": "incorrect"})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json(), {"detail": "Invalid email or password."})
        claims = decode_access_token(self.headers["Authorization"].split()[1])
        legacy = claims.copy()
        legacy.pop("pwdv")
        for payload in (None, legacy, dict(claims, exp=0), dict(claims, uid="previous-owner")):
            headers = {}
            if payload:
                token = jwt.encode(payload, get_jwt_key(), algorithm=config.jwt_algorithm)
                headers = {"Authorization": f"Bearer {token}"}
            self.assertEqual((await self.client.post(PASSWORD, headers=headers, json=CHANGE)).status_code, 401)
        with self.engine.begin() as connection:
            connection.execute(update(User).values(is_active=False))
        response = await self.client.post(PASSWORD, headers=self.headers, json=CHANGE)
        self.assertEqual(response.status_code, 401)
        self.assertEqual((await self.client.get(ME, headers=self.headers)).status_code, 401)
        disabled = await self.client.post("/api/auth/login", json={"email": EMAIL, "password": OLD})
        self.assertEqual(disabled.status_code, 403)

    async def test_stale_password_write_does_not_replace_a_concurrent_change(self):
        with Session(self.engine) as session:
            previous = session.scalar(select(User.password_hash))
        response = await self.client.post(PASSWORD, headers=self.headers, json=CHANGE)
        self.assertEqual(response.status_code, 204)
        with Session(self.engine) as session, session.begin():
            updated = await UserRepository(AsyncSessionAdapter(session)).replace_password(
                user_id=self.user["id"], uid=self.user["uid"], previous_hash=previous, password_hash=previous,
            )
            self.assertFalse(updated)
        await self.login(EMAIL, NEW)
