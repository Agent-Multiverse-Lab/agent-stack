"""离线验证任务中心检索、统计和权限的一致性。"""

import unittest
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.tasks.background_jobs import router
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Department, KnowledgeBase, KnowledgeFile, KnowledgeIdentity, KnowledgeTask, User
from test.integration.test_knowledge_workspace import AsyncSessionAdapter


class TaskCenterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        models = (User, Department, KnowledgeIdentity, KnowledgeBase, KnowledgeFile, KnowledgeTask)
        KnowledgeBase.metadata.create_all(engine, tables=[model.__table__ for model in models])
        session = Session(engine, expire_on_commit=False)
        self.addCleanup(session.close)
        session.add_all([
            User(uid="owner", email="owner@test", password_hash="x"),
            User(uid="other", email="other@test", password_hash="x"),
            KnowledgeBase(uid="owner", kb_id="docs", name="资料 100%_A"),
            KnowledgeBase(uid="owner", kb_id="notes", name="资料 100XXA"),
            KnowledgeBase(uid="owner", kb_id="managed", name="资料管理", settings={"_managed": True}),
            KnowledgeBase(uid="other", kb_id="private", name="资料私有"),
        ])
        session.add(KnowledgeFile(
            file_id="document", kb_id="docs", original_file_name="example.txt",
            original_object_name="original/example", content_type="text/plain", file_size=1,
        ))
        for task_id, kb_id, operation, status, uid in [
            ("alpha", "docs", "parse", "failed", "owner"),
            ("beta", "docs", "parse", "pending", "owner"),
            ("gamma", "docs", "parse", "failed", "owner"),
            ("delta", "docs", "index", "completed", "owner"),
            ("epsilon", "notes", "parse", "running", "owner"),
            ("hidden", "managed", "parse", "failed", "owner"),
            ("foreign", "private", "parse", "failed", "other"),
        ]:
            payload = {"file_ids": ["document"]} if task_id == "alpha" else {}
            session.add(KnowledgeTask(task_id=task_id, kb_id=kb_id, operation=operation, status=status, uid=uid, payload=payload))
        session.commit()

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: AsyncSessionAdapter(session)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="owner")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_search_and_counts(self):
        filters = {"operation": "parse", "q": "  资料 100%_a "}
        page = await self.client.get("/api/tasks", params={**filters, "status": "failed", "offset": 1, "limit": 1})
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual([(row["task_id"], row["kb_name"]) for row in page.json()], [("alpha", "资料 100%_A")])
        self.assertNotIn("results", page.json()[0])
        summary = await self.client.get("/api/tasks/summary", params=filters)
        self.assertEqual(summary.json(), {"status_counts": {"failed": 2, "pending": 1}})
        for q, expected in [("ALP", ["alpha"]), ("ote", ["epsilon"]), ("%", ["alpha", "beta", "gamma", "delta"]),
                            ("_", ["alpha", "beta", "gamma", "delta"]), ("missing", [])]:
            result = await self.client.get("/api/tasks", params={"q": q})
            self.assertCountEqual([row["task_id"] for row in result.json()], expected)
        scoped = await self.client.get("/api/tasks/summary", params={"kb_id": "notes", "q": "资料"})
        self.assertEqual(scoped.json(), {"status_counts": {"running": 1}})

    async def test_visibility_and_validation(self):
        for path in ("/api/tasks", "/api/tasks/summary"):
            self.assertEqual((await self.client.get(path, params={"q": "a" * 129})).status_code, 422)
            self.assertEqual((await self.client.get(path, params={"kb_id": "private"})).status_code, 404)
        rows = (await self.client.get("/api/tasks", params={"q": "   "})).json()
        self.assertCountEqual([row["task_id"] for row in rows], ["alpha", "beta", "gamma", "delta", "epsilon"])
        counts = (await self.client.get("/api/tasks/summary")).json()
        self.assertEqual(counts["status_counts"], {"failed": 2, "pending": 1, "completed": 1, "running": 1})
        detail = (await self.client.get("/api/tasks/alpha")).json()
        self.assertIn("results", detail)
        self.assertNotIn("kb_name", detail)
        for task_id in ("hidden", "foreign"):
            path = f"/api/tasks/{task_id}"
            self.assertEqual((await self.client.get(path)).status_code, 404)
            for action in ("retry", "cancel"):
                self.assertEqual((await self.client.post(f"{path}/{action}")).status_code, 404)

    async def test_retry_conflict_and_cancellation_receipts(self):
        retry = await self.client.post("/api/tasks/alpha/retry")
        self.assertEqual(retry.status_code, 202, retry.text)
        receipt = retry.json()
        self.assertNotEqual(receipt["task_id"], "alpha")
        self.assertEqual(receipt["file_ids"], ["document"])
        self.assertEqual((await self.client.post("/api/tasks/alpha/retry")).status_code, 409)
        self.assertEqual((await self.client.get("/api/tasks/alpha")).json()["status"], "failed")
        cancelled = await self.client.post(f"/api/tasks/{receipt['task_id']}/cancel")
        self.assertEqual(cancelled.json()["status"], "cancelled")
        running = await self.client.post("/api/tasks/epsilon/cancel")
        self.assertEqual(running.json()["status"], "running")
        self.assertTrue(running.json()["cancel_requested"])
        self.assertEqual((await self.client.post("/api/tasks/delta/retry")).status_code, 422)
