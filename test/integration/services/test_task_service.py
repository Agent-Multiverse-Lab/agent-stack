"""任务中心和定时请求的 PostgreSQL 事务、归属和 HTTP 回归。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import func, select

from backend.agents.services import schedule_service
from backend.database.models import (
    AgentRun,
    AgentRunRequest,
    AgentSchedule,
    AgentTurn,
    KnowledgeFile,
    KnowledgeTask,
    User,
)
from backend.database.repositories.task_repository import LeaseLost, TaskLease, claim_next
from backend.service import knowledge_service
from backend.worker import task_worker
from test.integration.services.task_case import TaskCase


class TaskIntegrationTests(TaskCase):
    async def test_upload_progress_and_owner(self):
        data = await self.upload()
        self.storage.adownload_file.assert_not_awaited()
        path = "/tasks/" + data["task_id"]
        self.assertEqual((await self.client.get(path)).json()["stage"], "queued")
        self.assertEqual((await self.client.get(path)).json()["file_names"][data["file_id"]], "demo.txt")
        manual = await self.client.post("/knowledge/bases/kb/files/" + data["file_id"] + "/parse")
        self.assertEqual(manual.status_code, 202)
        self.assertEqual(manual.json()["task_id"], data["task_id"])
        self.uid = "other"
        self.assertEqual((await self.client.get("/tasks")).json(), [])
        self.assertEqual((await self.client.get(path)).status_code, 404)
        for action in ("cancel", "retry"):
            self.assertEqual((await self.client.post(path + "/" + action)).status_code, 404)
        self.uid = "owner"
        stages = []

        async def download(*args):
            stages.append((await self.client.get(path)).json()["stage"])
            return b"hello"

        async def save(*args):
            stages.append((await self.client.get(path)).json()["stage"])

        self.storage.adownload_file.side_effect = download
        self.storage.aupload_file.side_effect = save
        self.assertCountEqual(
            await asyncio.gather(task_worker.work_once(), task_worker.work_once()), [True, False]
        )
        self.assertEqual(stages, ["downloading", "saving"])
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["completed"], detail["total"]), ("completed", 1, 1))
        self.assertNotIn("lease_token", detail)
        async with self.sessions() as db:
            self.assertEqual((await db.get(KnowledgeFile, data["file_id"])).status, "parsed")
        self.assertEqual((await self.client.get("/tasks?operation=parse&status=running")).json(), [])

    async def test_crash_takeover_and_stale_writer(self):
        data = await self.upload()
        async with self.sessions() as db:
            row = await claim_next(db)
            old = TaskLease(row.task_id, row.lease_token)
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            (await db.get(KnowledgeFile, data["file_id"])).status = "parsing"
            await db.commit()
        self.assertTrue(await task_worker.work_once())
        async with self.sessions() as db:
            row = await db.get(KnowledgeTask, data["task_id"])
            self.assertEqual((row.status, row.attempts), ("completed", 2))
            with self.assertRaises(LeaseLost):
                await old.progress(db, "saving")

    async def test_upload_transaction_rollback_cleans_object(self):
        data = await self.upload(False)
        self.assertIsNone(data["task_id"])
        self.assertEqual((await self.client.get("/tasks")).json(), [])
        with patch.object(knowledge_service, "stage_task", side_effect=RuntimeError("rollback")):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                await self.upload(name="rollback.txt")
        self.storage.adelete_file.assert_awaited_once()
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(KnowledgeFile)), 1)

    async def create_schedule(self, minutes=None):
        due = datetime.now(UTC) + timedelta(hours=1)
        response = await self.client.post(
            "/agent/schedules",
            json={
                "thread_id": "thread",
                "start_at": due.isoformat(),
                "query": "daily update",
                "interval_minutes": minutes,
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["schedule_id"], due

    async def fire(self, now):
        async with self.sessions() as db:
            return await schedule_service.fire_one(db, now)

    async def test_parallel_schedule_uses_existing_submit_and_deduplicates(self):
        sid, due = await self.create_schedule(30)
        now = due + timedelta(minutes=95)
        self.assertCountEqual(await asyncio.gather(self.fire(now), self.fire(now)), [True, False])
        self.enqueue.assert_awaited_once()
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, sid)
            self.assertEqual(row.next_fire_at, due + timedelta(minutes=120))
            run = (await db.scalars(select(AgentRun))).one()
            self.assertEqual(run.request_id, row.last_request_id)
            self.assertIsNotNone(run.turn_id)
            self.assertEqual((await db.get(AgentTurn, run.turn_id)).agent_session_id, run.agent_session_id)
            self.assertEqual(run.run_metadata["model_spec"], "test:model")
        self.assertTrue(await self.fire(due + timedelta(minutes=120)))
        async with self.sessions() as db:
            statuses = (await db.scalars(select(AgentRunRequest.status))).all()
            self.assertCountEqual(statuses, ["dispatched", "queued"])
        self.enqueue.assert_awaited_once()

    async def test_schedule_ownership_pause_resume_and_delete(self):
        sid, due = await self.create_schedule()
        path = "/agent/schedules/" + sid
        self.uid = "other"
        self.assertEqual((await self.client.delete(path)).status_code, 404)
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 404)
        self.uid = "owner"
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 200)
        self.assertFalse(await self.fire(due))
        await self.client.patch(path, json={"enabled": True})
        self.assertTrue(await self.fire(due))
        self.assertFalse(await self.fire(due))
        self.assertIsNone((await self.client.get(path)).json()["next_fire_at"])
        self.assertEqual((await self.client.delete(path)).status_code, 204)

    async def test_disabled_owner_is_not_dispatched(self):
        sid, due = await self.create_schedule(30)
        async with self.sessions.begin() as db:
            (await db.scalar(select(User))).is_active = False
        self.assertTrue(await self.fire(due))
        self.enqueue.assert_not_awaited()
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, sid)
            self.assertFalse(row.enabled)
            self.assertIsNotNone(row.last_error)

    async def test_migration_round_trip_preserves_pending_task(self):
        import importlib

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        migration = importlib.import_module("migrate.versions.0039_task_service_schedules")

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                migration.downgrade()
                migration.upgrade()

        data = await self.upload()
        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)
        self.assertTrue(await task_worker.work_once())
        async with self.sessions() as db:
            self.assertEqual((await db.get(KnowledgeTask, data["task_id"])).status, "completed")

    async def test_interrupted_submit_rolls_back_due_time(self):
        sid, due = await self.create_schedule()
        with patch.object(
            schedule_service, "submit_agent_run_request", side_effect=RuntimeError("worker lost")
        ):
            with self.assertRaises(RuntimeError):
                await self.fire(due)
        async with self.sessions() as db:
            self.assertEqual((await db.get(AgentSchedule, sid)).next_fire_at, due)
        self.assertTrue(await self.fire(due))
        self.enqueue.assert_awaited_once()

    async def test_stop_at_file_boundary_then_retry_remaining(self):
        first, second = await self.upload(False), await self.upload(False, name="second.txt")
        from backend.service import task_service

        async with self.sessions() as db:
            task = await task_service.create_task(
                db, "owner", "kb", "parse", {"file_ids": [first["file_id"], second["file_id"]]}
            )
        path = "/tasks/" + task["task_id"]

        async def cancel_during_read(*args):
            response = await self.client.post(path + "/cancel")
            self.assertTrue(response.json()["cancel_requested"])
            return b"hello"

        self.storage.adownload_file.side_effect = cancel_during_read
        await task_worker.work_once()
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["completed"]), ("cancelled", 1))
        retry = await self.client.post(path + "/retry")
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json()["file_ids"], [second["file_id"]])
        self.assertEqual((await self.client.post(path + "/retry")).status_code, 409)

    async def test_failure_is_visible_and_claims_stop_at_limit(self):
        data = await self.upload()
        self.storage.adownload_file.side_effect = ValueError("read failed")
        await task_worker.work_once()
        path = "/tasks/" + data["task_id"]
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["failed"]), ("failed", 1))
        self.assertEqual(detail["results"][0]["error"], "read failed")
        retry = (await self.client.post(path + "/retry")).json()
        async with self.sessions() as db:
            row = await claim_next(db)
            self.assertEqual(row.task_id, retry["task_id"])
            row.attempts = 3
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()
        self.assertFalse(await task_worker.work_once())
        self.assertEqual((await self.client.get("/tasks/" + retry["task_id"])).json()["status"], "failed")
