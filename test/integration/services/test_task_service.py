"""任务中心和定时请求的 PostgreSQL 事务、归属和 HTTP 回归。"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import func, select, update

from backend.configs import config
from backend.infrastructure.database.models import (
    AgentRun,
    AgentRunRequest,
    AgentSchedule,
    AgentScheduleOccurrence,
    AgentSession,
    AgentTurn,
    KnowledgeFile,
    KnowledgeTask,
    User,
)
from backend.services.agent_service import schedules as schedule_service
from backend.services.knowledge_service import operations as knowledge_service
from backend.services.knowledge_service import task_execution
from backend.services.knowledge_service.repositories.task_repository import LeaseLost, TaskLease, claim_next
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
            await asyncio.gather(task_execution.work_once(), task_execution.work_once()), [True, False]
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
        self.assertTrue(await task_execution.work_once())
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
            "/scheduled-tasks",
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

    async def test_due_schedule_cannot_reopen_a_stopped_tree(self):
        schedule_id, due = await self.create_schedule()
        async with self.sessions.begin() as db:
            target = await db.scalar(select(AgentSession).where(AgentSession.thread_id == "thread"))
            target.cooperation_stopped = True
        self.assertTrue(await self.fire(due))
        async with self.sessions() as db:
            self.assertTrue(await db.scalar(select(AgentSession.cooperation_stopped).where(AgentSession.thread_id == "thread")))
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentRunRequest)), 0)
            occurrence = await db.scalar(select(AgentScheduleOccurrence).where(AgentScheduleOccurrence.schedule_id == schedule_id))
            self.assertEqual(occurrence.status, "failed")
            self.assertIn("协作树已停止", occurrence.error)
        self.enqueue.assert_not_awaited()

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
            self.assertEqual(statuses, ["dispatched"])
        self.enqueue.assert_awaited_once()
        path = f"/scheduled-tasks/{sid}/occurrences"
        response = await self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        skipped, submitted = response.json()
        self.assertEqual(skipped["status"], "skipped")
        self.assertIsNone(skipped["request_id"])
        self.assertEqual(submitted["status"], "submitted")
        self.assertEqual(submitted["request_id"], submitted["occurrence_id"])
        self.assertEqual(submitted["request_status"], "dispatched")
        self.assertEqual((submitted["turn_id"], submitted["run_id"]), (run.turn_id, run.id))
        self.assertEqual((await self.client.get(path + "?offset=1&limit=1")).json(), [submitted])
        self.uid = "other"
        self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_schedule_ownership_pause_resume_and_delete(self):
        sid, due = await self.create_schedule()
        path = "/scheduled-tasks/" + sid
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

    async def test_schedule_create_retry_edit_and_archive(self):
        key = {"Idempotency-Key": str(uuid4())}
        data = {"name": " Morning ", "query": "Report", "thread_id": "thread", "start_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()}
        requests = [self.client.post("/scheduled-tasks", json=data, headers=key) for _ in range(2)]
        first, second = await asyncio.gather(*requests)
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(first.json(), second.json())
        row = first.json()
        self.assertEqual((row["thread_title"], row["session_available"], row["name"]), ("Thread", True, "Morning"))
        self.assertNotIn("create_key", row)
        self.assertEqual((await self.client.get("/scheduled-tasks")).json(), [row])
        path = "/scheduled-tasks/" + row["schedule_id"]
        self.uid = "other"
        self.assertEqual((await self.client.patch(path, json={"query": "other"})).status_code, 404)
        self.assertEqual((await self.client.post(path + "/run-now", headers=key)).status_code, 404)
        self.assertEqual((await self.client.get("/scheduled-tasks")).json(), [])
        self.uid = "owner"
        self.assertEqual((await self.client.patch(path, json={"thread_id": "other"})).status_code, 422)
        changed = await self.client.patch(path, json={"name": None, "query": "Weekly", "interval_minutes": 10080})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["next_fire_at"], row["next_fire_at"])
        self.assertIsNone(changed.json()["name"])
        self.assertEqual((await self.client.post("/scheduled-tasks", json=data, headers=key)).json(), changed.json())
        self.assertEqual((await self.client.post("/scheduled-tasks", json={**data, "query": "changed"}, headers=key)).status_code, 409)
        async with self.sessions.begin() as db:
            await db.execute(update(AgentSession).where(AgentSession.thread_id == "thread").values(deleted_at=datetime.now(UTC)))
        archived = (await self.client.get(path)).json()
        self.assertEqual((archived["thread_title"], archived["session_available"]), (None, False))
        self.assertEqual((await self.client.post(path + "/run-now", headers=key)).status_code, 404)
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 200)
        self.assertEqual((await self.client.patch(path, json={"enabled": True})).status_code, 404)
        self.assertEqual((await self.client.delete(path)).status_code, 204)

    async def test_schedule_manual_run_is_idempotent_and_preserves_paused_clock(self):
        sid, _ = await self.create_schedule(30)
        path = f"/scheduled-tasks/{sid}"
        paused = (await self.client.patch(path, json={"enabled": False})).json()
        key = {"Idempotency-Key": str(uuid4())}
        with patch.object(config, "enable_run_queue", False):
            self.assertEqual((await self.client.post(path + "/run-now", headers=key)).status_code, 503)
            self.assertEqual((await self.client.patch(path, json={"enabled": True})).status_code, 503)
        self.assertEqual((await self.client.post(path + "/run-now")).status_code, 422)
        responses = await asyncio.gather(*(self.client.post(path + "/run-now", headers=key) for _ in range(2)))
        self.assertEqual([response.status_code for response in responses], [200, 200])
        first, second = (response.json() for response in responses)
        self.assertEqual(first["occurrence_id"], second["occurrence_id"])
        current = (await self.client.get(path)).json()
        self.assertFalse(current["enabled"])
        self.assertEqual(current["next_fire_at"], paused["next_fire_at"])
        self.assertEqual(current["last_request_id"], first["occurrence_id"])
        another = await self.client.post(path + "/run-now", headers={"Idempotency-Key": str(uuid4())})
        self.assertEqual(another.json()["status"], "skipped")
        self.assertFalse(another.json()["session_available"])
        previous = (await self.client.post(path + "/run-now", headers=key)).json()
        self.assertEqual((previous["trigger"], previous["status"], previous["session_available"]), ("manual", "submitted", True))
        self.assertEqual((await self.client.get(path + "/occurrences")).json(), [another.json(), previous])
        self.enqueue.assert_awaited_once()
        async with self.sessions.begin() as db:
            await db.execute(update(AgentSession).where(AgentSession.thread_id == "thread").values(deleted_at=datetime.now(UTC)))
        self.assertFalse((await self.client.get(path + "/occurrences")).json()[1]["session_available"])

    async def test_schedule_pending_manual_dispatch_recovers_original_instructions(self):
        sid, _ = await self.create_schedule()
        path = f"/scheduled-tasks/{sid}"
        with patch.object(schedule_service, "submit_agent_run_request", side_effect=RuntimeError("temporary")):
            response = await self.client.post(path + "/run-now", headers={"Idempotency-Key": str(uuid4())})
        self.assertEqual(response.json()["status"], "dispatching")
        self.assertEqual((await self.client.patch(path, json={"query": "different"})).status_code, 409)
        await self.age_dispatches()
        with patch.object(schedule_service, "get_session_maker", return_value=self.sessions):
            self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 1)
        self.assertEqual((await self.client.get(path + "/occurrences")).json()[0]["status"], "submitted")
        self.enqueue.assert_awaited_once()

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
        occurrences = importlib.import_module("migrate.versions.0052_schedule_occurrences")
        management = importlib.import_module("migrate.versions.0059_schedule_management")

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                management.downgrade()
                occurrences.downgrade()
                migration.downgrade()
                migration.upgrade()
                occurrences.upgrade()
                management.upgrade()

        data = await self.upload()
        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)
        self.assertTrue(await task_execution.work_once())
        async with self.sessions() as db:
            self.assertEqual((await db.get(KnowledgeTask, data["task_id"])).status, "completed")

    async def test_occurrence_migration_on_existing_due_schedule(self):
        import importlib

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        occurrences = importlib.import_module("migrate.versions.0052_schedule_occurrences")
        management = importlib.import_module("migrate.versions.0059_schedule_management")

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                management.downgrade()
                occurrences.downgrade()
                occurrences.upgrade()
                management.upgrade()

        sid, due = await self.create_schedule()
        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)
        self.assertTrue(await self.fire(due))
        self.assertEqual((await self.client.get(f"/scheduled-tasks/{sid}/occurrences")).json()[0]["status"], "submitted")

    async def test_due_batch_isolates_a_failed_submission_and_recovers_once(self):
        first, _ = await self.create_schedule()
        second, _ = await self.create_schedule()
        async with self.sessions.begin() as db:
            (await db.get(AgentSchedule, first)).next_fire_at = datetime.now(UTC) - timedelta(minutes=5)
            (await db.get(AgentSchedule, second)).next_fire_at = datetime.now(UTC) - timedelta(minutes=2)
        submit = schedule_service.submit_agent_run_request

        async def first_is_unavailable(**kwargs):
            if kwargs["request_input"].request_metadata["schedule_id"] == first:
                raise RuntimeError("temporarily unavailable")
            return await submit(**kwargs)

        with patch.object(schedule_service, "get_session_maker", return_value=self.sessions):
            with patch.object(schedule_service, "submit_agent_run_request", side_effect=first_is_unavailable):
                self.assertEqual(await schedule_service.claim_and_dispatch_due_jobs(), 2)
            async with self.sessions() as db:
                rows = (await db.scalars(select(AgentScheduleOccurrence))).all()
                self.assertEqual({r.schedule_id: r.status for r in rows}, {first: "dispatching", second: "submitted"})
            await self.age_dispatches()
            self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 1)
            self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 0)
        async with self.sessions() as db:
            statuses = (await db.scalars(select(AgentRunRequest.status))).all()
            self.assertCountEqual(statuses, ["queued", "dispatched"])

    async def age_dispatches(self):
        async with self.sessions.begin() as db:
            await db.execute(update(AgentScheduleOccurrence).where(
                AgentScheduleOccurrence.status == "dispatching"
            ).values(updated_at=datetime.now(UTC) - timedelta(minutes=1)))

    async def test_interrupted_submit_leaves_one_recoverable_intent(self):
        sid, due = await self.create_schedule()
        with patch.object(schedule_service, "submit_agent_run_request", side_effect=RuntimeError("worker lost")):
            with self.assertRaises(RuntimeError):
                await self.fire(due)
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, sid)
            self.assertIsNone(row.next_fire_at)
            self.assertFalse(row.enabled)
            occurrence = (await db.scalars(select(AgentScheduleOccurrence))).one()
            self.assertEqual(occurrence.status, "dispatching")
            self.assertEqual(occurrence.scheduled_for, due)
        self.assertFalse(await self.fire(due))
        recover = schedule_service.recover_scheduled_dispatches
        with patch.object(schedule_service, "get_session_maker", return_value=self.sessions):
            self.assertEqual(await recover(), 0)
            await self.age_dispatches()
            self.assertCountEqual(await asyncio.gather(recover(), recover()), [0, 1])
            self.assertEqual(await recover(), 0)
        self.enqueue.assert_awaited_once()
        async with self.sessions() as db:
            self.assertEqual((await db.scalars(select(AgentRunRequest.request_id))).one(), occurrence.occurrence_id)
            self.assertEqual((await db.get(AgentScheduleOccurrence, occurrence.occurrence_id)).status, "submitted")

    async def test_post_commit_exception_does_not_reopen_intent(self):
        sid, due = await self.create_schedule()
        submit = schedule_service.submit_agent_run_request

        async def crash_after_commit(**kwargs):
            await submit(**kwargs)
            raise RuntimeError("response lost")

        with patch.object(schedule_service, "submit_agent_run_request", side_effect=crash_after_commit):
            self.assertTrue(await self.fire(due))
        history = (await self.client.get(f"/scheduled-tasks/{sid}/occurrences")).json()
        self.assertEqual([item["status"] for item in history], ["submitted"])
        self.enqueue.assert_awaited_once()

    async def test_active_queued_request_prevents_repeated_occurrences(self):
        _, first = await self.create_schedule()
        self.assertTrue(await self.fire(first))
        sid, due = await self.create_schedule(30)
        self.assertTrue(await self.fire(due))
        self.assertTrue(await self.fire(due + timedelta(minutes=30)))
        path = f"/scheduled-tasks/{sid}/occurrences"
        history = (await self.client.get(path)).json()
        self.assertEqual([item["status"] for item in history], ["skipped", "submitted"])
        self.assertEqual(history[1]["request_status"], "queued")
        self.assertIsNone(history[1]["turn_id"])
        self.enqueue.assert_awaited_once()

    async def test_paused_plan_and_skipped_overlaps_preserve_only_one_dispatch(self):
        sid, due = await self.create_schedule(5)
        async with self.sessions() as db:
            await schedule_service._claim_due(db, due)
        self.assertTrue(await self.fire(due + timedelta(minutes=5)))
        await self.age_dispatches()
        path = f"/scheduled-tasks/{sid}"
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 200)
        with patch.object(schedule_service, "get_session_maker", return_value=self.sessions):
            self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 0)
        history = (await self.client.get(path + "/occurrences")).json()
        self.assertEqual([item["status"] for item in history], ["skipped", "cancelled"])
        self.enqueue.assert_not_awaited()
        self.assertEqual((await self.client.delete(path)).status_code, 204)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentScheduleOccurrence)), 0)

    async def test_stop_at_file_boundary_then_retry_remaining(self):
        first, second = await self.upload(False), await self.upload(False, name="second.txt")
        from backend.services.knowledge_service import tasks as task_service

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
        await task_execution.work_once()
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["completed"]), ("cancelled", 1))
        retry = await self.client.post(path + "/retry")
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json()["file_ids"], [second["file_id"]])
        self.assertEqual((await self.client.post(path + "/retry")).status_code, 409)

    async def test_failure_is_visible_and_claims_stop_at_limit(self):
        data = await self.upload()
        self.storage.adownload_file.side_effect = ValueError("read failed")
        await task_execution.work_once()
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
        self.assertFalse(await task_execution.work_once())
        self.assertEqual((await self.client.get("/tasks/" + retry["task_id"])).json()["status"], "failed")
