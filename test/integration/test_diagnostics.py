"""诊断数据的权限和隐私。"""

import unittest
from collections import deque
from unittest.mock import patch

from fastapi import APIRouter, FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from backend.api.dependencies.auth import get_current_user
from backend.api.middleware.diagnostics import DIAGNOSTICS_PATH, DiagnosticsMiddleware, recent_requests
from backend.api.router.dashboard.diagnostics import router
from backend.configs import config
from backend.infrastructure.database import User


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.add_middleware(DiagnosticsMiddleware)
        app.include_router(router, prefix="/api")

        @app.post("/api/sample/{item}")
        async def sample(item: str):
            if item == "secret":
                raise HTTPException(422, "private-input")
            if item == "exception":
                raise RuntimeError("private-exception")
            return {"content": "private-response"}

        self.app = app
        self.enterContext(patch("backend.api.middleware.diagnostics._events", deque(maxlen=2)))
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        self.enterContext(patch.object(config, "default_chat_model", "private-model"))
        self.client = AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_reject_non_admin(self):
        self.app.dependency_overrides[get_current_user] = lambda: User(email="me@example.test")
        self.assertEqual(403, (await self.client.get(DIAGNOSTICS_PATH)).status_code)

    async def test_reused_router_preserves_prefixes_without_recording_values(self):
        inner = APIRouter()

        @inner.get("/items/{item_id}")
        async def read_item(item_id: str):
            return {"id": item_id}

        outer = APIRouter()
        outer.include_router(inner, prefix="/nested")
        for prefix in ("/api/first", "/api/second"):
            self.app.include_router(outer, prefix=prefix)
            response = await self.client.get(f"{prefix}/nested/items/private-value")
            self.assertEqual(200, response.status_code)

        self.assertEqual(
            ["/api/first/nested/items/{item_id}", "/api/second/nested/items/{item_id}"],
            [event.route for event in recent_requests()],
        )

    async def test_only_templates_and_safe_settings(self):
        self.app.dependency_overrides[get_current_user] = lambda: User(email="admin@example.test")
        for item in ("old", "secret", "exception"):
            await self.client.post(
                f"/api/sample/{item}?key=private-key", json={"body": "private-body"},
                headers={"Authorization": "Bearer private-token"},
            )
        await self.client.get(DIAGNOSTICS_PATH)
        result = await self.client.get(DIAGNOSTICS_PATH)
        self.assertEqual(200, result.status_code)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertNotIn("private", result.text)
        self.assertNotIn("secret", result.text)
        self.assertNotIn("@example", result.text)
        self.assertTrue(result.json()["settings"]["chat_model_configured"])
        events = result.json()["events"]
        self.assertEqual(["WARN", "ERROR"], [r["level"] for r in events])
        self.assertEqual([422, 500], [r["status"] for r in events])
        for row in events:
            self.assertEqual("/api/sample/{item}", row["route"])
            self.assertGreaterEqual(row["duration_ms"], 0)
