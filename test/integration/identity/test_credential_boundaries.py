"""联合安装时，不同凭据路径各自鉴权，管理员身份不会扩大令牌权限。"""

import secrets
from unittest import IsolatedAsyncioTestCase
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.knowledge_mcp import KnowledgeMcp, KnowledgeMcpTransport
from backend.api.middleware import AuthMiddleware
from backend.api.router import api_router
from backend.infrastructure.database import User, get_db
from backend.services.identity_service import personal_keys
from backend.services.identity_service.auth import create_access_token
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter, configure_test_auth

AGENTS = "/api/v1/agents/"
DIAGNOSTICS = "/api/dashboard/diagnostics"


def auth(token):
    return {"Authorization": f"Bearer {token}"}


class CredentialBoundaries(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        configure_test_auth(self, admin_emails="staff@example.com")
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        session = Session(engine, expire_on_commit=False)
        self.addCleanup(session.close)
        db = AsyncSessionAdapter(session)
        self.user = User(uid="staff", email="staff@example.com", password_hash=secrets.token_hex(32))
        session.add(self.user)
        session.commit()
        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        app.add_middleware(KnowledgeMcpTransport)
        app.state.knowledge_mcp = KnowledgeMcp()
        app.include_router(api_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: db
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost")
        self.addAsyncCleanup(self.client.aclose)
        self.login = create_access_token(
            self.user.id, self.user.uid, self.user.email, password_hash=self.user.password_hash,
        )
        _, self.key = await personal_keys.issue_key(
            db, self.user, request_id=str(uuid4()), name="test", access_level="agents", expires_at=None,
        )

    async def test_valid_scoped_tokens_cannot_manage_or_issue_credentials(self):
        self.assertEqual(200, (await self.client.get(DIAGNOSTICS, headers=auth(self.login))).status_code)
        token = self.key
        self.assertEqual(200, (await self.client.get(AGENTS, headers=auth(token))).status_code)
        for path in (DIAGNOSTICS, "/api/auth/me", "/api/auth/me/api-keys",
                     "/api/knowledge/bases/one/mcp-keys", "/api/app/v1/agent"):
            result = await self.client.get(path, headers=auth(token))
            self.assertEqual(403, result.status_code, path)
        mcp = await self.client.post("/api/mcp", headers=auth(token))
        self.assertEqual(401, mcp.status_code)
        app = await self.client.get("/api/app/v1/agent", headers={"X-App-Key": token, "X-End-User-Id": "staff"})
        self.assertEqual(401, app.status_code)

    async def test_head_does_not_inherit_personal_key_get_access(self):
        result = await self.client.head(AGENTS, headers=auth(self.key))
        self.assertEqual(403, result.status_code)

    async def test_no_credential_fallback(self):
        duplicate = [("Authorization", f"Bearer {token}") for token in (self.login, self.key)]
        self.assertEqual(401, (await self.client.get(DIAGNOSTICS, headers=duplicate)).status_code)
        self.user.password_hash = secrets.token_hex(32)
        for token in (self.login, self.key):
            result = await self.client.get(AGENTS, headers=auth(token))
            self.assertEqual(401, result.status_code)
