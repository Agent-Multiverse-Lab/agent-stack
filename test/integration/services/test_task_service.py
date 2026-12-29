"""任务中心和定时请求的 PostgreSQL 事务、归属和 HTTP 回归。"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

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
    Message,
    User,
)
from backend.services.agent_service import schedules as schedule_service
from backend.services.knowledge_service import task_execution
from backend.services.knowledge_service import tasks as task_service
from backend.services.knowledge_service.repositories.task_repository import MAX_ATTEMPTS, LeaseLost, TaskLease, claim_next
from backend.worker import lease
from test.integration.services.task_case import TaskCase


class TaskIntegrationTests(TaskCase):
    async def test_upload_progress_and_owner(self):
        data = await self.upload()
        async with self.sessions() as db:
            file = await db.get(KnowledgeFile, data["file_id"])
            self.assertIsNone(file.markdown_object_name)
            self.assertEqual(await self.storage.adownload_file(self.bucket, file.original_object_name), b"hello")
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
        async with self.pause_at_stage("saving"):
            self.assertEqual((await self.client.get(path)).json()["stage"], "saving")
            self.assertFalse(await task_execution.work_once())
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["completed"], detail["total"]), ("completed", 1, 1))
        self.assertNotIn("lease_token", detail)
        async with self.sessions() as db:
            file = await db.get(KnowledgeFile, data["file_id"])
            self.assertEqual(file.status, "parsed")
            markdown = await self.storage.adownload_file(self.bucket, file.markdown_object_name)
            self.assertEqual(markdown.strip(), b"hello")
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
        async with self.sessions.begin() as db:
            original = (await db.get(KnowledgeFile, data["file_id"])).original_object_name
            await db.execute(text("ALTER TABLE knowledge_task ADD CONSTRAINT reject_parse CHECK (operation <> 'parse')"))
        with self.assertRaisesRegex(IntegrityError, "reject_parse"):
            await self.upload(name="rollback.txt")
        client = self.storage.get_client()
        objects = list(client.list_objects(self.bucket, recursive=True))
        self.assertEqual([item.object_name for item in objects], [original])
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(KnowledgeFile)), 1)

    async def create_schedule(self, minutes=None, *, query="daily update"):
        due = datetime.now(UTC) + timedelta(hours=1)
        response = await self.client.post(
            "/scheduled-tasks",
            json={
                "thread_id": "thread",
                "start_at": due.isoformat(),
                "query": query,
                "interval_minutes": minutes,
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["schedule_id"], due

    async def fire(self, now):
        async with self.sessions() as db:
            return await schedule_service.fire_one(db, now)

    @asynccontextmanager
    async def reject_submission(self):
        # 触发意图已提交，但生成的输入消息无法写入。其他计划照常提交。
        async with self.sessions.begin() as db:
            await db.execute(text("ALTER TABLE message ADD CONSTRAINT reject_input CHECK (content <> 'blocked')"))
        try:
            yield
        finally:
            async with self.sessions.begin() as db:
                await db.execute(text("ALTER TABLE message DROP CONSTRAINT reject_input"))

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
        await self.assert_jobs()

    async def test_parallel_schedule_uses_existing_submit_and_deduplicates(self):
        sid, due = await self.create_schedule(30)
        now = due + timedelta(minutes=95)
        self.assertCountEqual(await asyncio.gather(self.fire(now), self.fire(now)), [True, False])
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, sid)
            self.assertEqual(row.next_fire_at, due + timedelta(minutes=120))
            run = (await db.scalars(select(AgentRun))).one()
            self.assertEqual(run.request_id, row.last_request_id)
            self.assertIsNotNone(run.turn_id)
            self.assertEqual((await db.get(AgentTurn, run.turn_id)).agent_session_id, run.agent_session_id)
            self.assertEqual(run.run_metadata["model_spec"], "test:model")
        await self.assert_jobs(run.id)
        self.assertTrue(await self.fire(due + timedelta(minutes=120)))
        async with self.sessions() as db:
            statuses = (await db.scalars(select(AgentRunRequest.status))).all()
            self.assertEqual(statuses, ["dispatched"])
        await self.assert_jobs(run.id)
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
        ended = (await self.client.get(path)).json()
        self.assertIsNone(ended["next_fire_at"])
        self.assertEqual((await self.client.patch(path, json={"enabled": True})).status_code, 422)
        restart = (due + timedelta(days=1)).isoformat()
        resumed = await self.client.patch(path, json={"enabled": True, "start_at": restart})
        self.assertTrue(resumed.json()["enabled"])
        self.assertEqual(datetime.fromisoformat(resumed.json()["next_fire_at"]), datetime.fromisoformat(restart))
        self.assertEqual(resumed.json()["last_request_id"], ended["last_request_id"])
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
        past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        for fields in ({}, {"query": None}, {"enabled": None}, {"start_at": None}, {"start_at": past}, {"thread_id": "other"}):
            with self.subTest(fields=fields):
                self.assertEqual((await self.client.patch(path, json=fields)).status_code, 422)
        self.assertEqual((await self.client.get(path)).json(), row)

        edit = {"name": "  Weekly  ", "query": "  Digest  ", "interval_minutes": 10080, "model_spec": "test:model"}
        weekly = (await self.client.patch(path, json=edit)).json()
        self.assertEqual((weekly["name"], weekly["query"], weekly["model_spec"]), ("Weekly", "Digest", "test:model"))
        self.assertEqual((weekly["interval_minutes"], weekly["next_fire_at"]), (10080, row["next_fire_at"]))
        clear = {"name": None, "model_spec": None, "interval_minutes": None}
        changed = await self.client.patch(path, json=clear)
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual({key: changed.json()[key] for key in clear}, clear)
        self.assertEqual(changed.json()["query"], "Digest")
        self.assertEqual((await self.client.post("/scheduled-tasks", json=data, headers=key)).json(), changed.json())
        self.assertEqual((await self.client.post("/scheduled-tasks", json={**data, "query": "changed"}, headers=key)).status_code, 409)
        async with self.sessions.begin() as db:
            await db.execute(update(AgentSession).where(AgentSession.thread_id == "thread").values(deleted_at=datetime.now(UTC)))
        archived = (await self.client.get(path)).json()
        self.assertEqual((archived["thread_title"], archived["session_available"]), (None, False))
        self.assertEqual((await self.client.post(path + "/run-now", headers=key)).status_code, 404)
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 200)
        self.assertEqual((await self.client.patch(path, json={"enabled": True})).status_code, 404)
        self.assertEqual((await self.client.patch(path, json={"query": "lost"})).status_code, 404)
        self.assertEqual((await self.client.get(path)).json()["query"], "Digest")
        self.assertEqual((await self.client.delete(path)).status_code, 204)

    async def test_schedule_manual_run_is_idempotent_and_preserves_paused_clock(self):
        sid, _ = await self.create_schedule(30)
        path = f"/scheduled-tasks/{sid}"
        paused = (await self.client.patch(path, json={"enabled": False})).json()
        key = {"Idempotency-Key": str(uuid4())}
        config.enable_run_queue = False
        self.assertEqual((await self.client.post(path + "/run-now", headers=key)).status_code, 503)
        self.assertEqual((await self.client.patch(path, json={"enabled": True})).status_code, 503)
        config.enable_run_queue = True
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
        await self.assert_jobs(previous["run_id"])
        overdue = datetime.now(UTC) - timedelta(minutes=45)
        async with self.sessions.begin() as db:
            (await db.get(AgentSchedule, sid)).next_fire_at = overdue
        resumed = (await self.client.patch(path, json={"enabled": True})).json()
        self.assertEqual(datetime.fromisoformat(resumed["next_fire_at"]), overdue + timedelta(hours=1))
        async with self.sessions.begin() as db:
            await db.execute(update(AgentSession).where(AgentSession.thread_id == "thread").values(deleted_at=datetime.now(UTC)))
        self.assertFalse((await self.client.get(path + "/occurrences")).json()[1]["session_available"])

    async def test_schedule_pending_manual_dispatch_recovers_original_instructions(self):
        sid, _ = await self.create_schedule(query="blocked")
        path = f"/scheduled-tasks/{sid}"
        async with self.reject_submission():
            response = await self.client.post(path + "/run-now", headers={"Idempotency-Key": str(uuid4())})
        self.assertEqual(response.json()["status"], "dispatching")
        self.assertEqual((await self.client.patch(path, json={"query": "different"})).status_code, 409)
        await self.assert_jobs()
        await self.age_dispatches()
        self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 1)
        item, = (await self.client.get(path + "/occurrences")).json()
        self.assertEqual(item["status"], "submitted")
        await self.assert_jobs(item["run_id"])
        async with self.sessions() as db:
            self.assertEqual((await db.scalars(select(Message.content))).one(), "blocked")

    async def test_disabled_owner_is_not_dispatched(self):
        sid, due = await self.create_schedule(30)
        async with self.sessions.begin() as db:
            (await db.scalar(select(User))).is_active = False
        self.assertTrue(await self.fire(due))
        await self.assert_jobs()
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, sid)
            self.assertFalse(row.enabled)
            self.assertIsNotNone(row.last_error)

    async def round_trip(self, *revisions):
        modules = [import_module(f"migrate.versions.{rev}") for rev in revisions]

        def migrate(conn):
            with Operations.context(MigrationContext.configure(conn)):
                for module in reversed(modules):
                    module.downgrade()
                for module in modules:
                    module.upgrade()

        async with self.engine.begin() as conn:
            await conn.run_sync(migrate)

    async def test_migration_round_trip_preserves_pending_task(self):
        data = await self.upload()
        await self.round_trip("0039_task_service_schedules", "0052_schedule_occurrences", "0059_schedule_management")
        self.assertTrue(await task_execution.work_once())
        async with self.sessions() as db:
            self.assertEqual((await db.get(KnowledgeTask, data["task_id"])).status, "completed")

    async def test_occurrence_migration_on_existing_due_schedule(self):
        sid, due = await self.create_schedule()
        await self.round_trip("0052_schedule_occurrences", "0059_schedule_management")
        self.assertTrue(await self.fire(due))
        occurrence, = (await self.client.get(f"/scheduled-tasks/{sid}/occurrences")).json()
        self.assertEqual(occurrence["status"], "submitted")
        await self.assert_jobs(occurrence["run_id"])

    async def age_dispatches(self):
        async with self.sessions.begin() as db:
            await db.execute(update(AgentScheduleOccurrence).where(
                AgentScheduleOccurrence.status == "dispatching"
            ).values(updated_at=datetime.now(UTC) - timedelta(minutes=1)))

    async def test_due_batch_isolates_a_failed_submission_and_recovers_once(self):
        first, _ = await self.create_schedule(query="blocked")
        second, _ = await self.create_schedule()
        due = datetime.now(UTC) - timedelta(minutes=5)
        async with self.sessions.begin() as db:
            (await db.get(AgentSchedule, first)).next_fire_at = due
            (await db.get(AgentSchedule, second)).next_fire_at = due + timedelta(minutes=3)
        async with self.reject_submission():
            self.assertEqual(await schedule_service.claim_and_dispatch_due_jobs(), 2)
        async with self.sessions() as db:
            row = await db.get(AgentSchedule, first)
            self.assertIsNone(row.next_fire_at)
            self.assertFalse(row.enabled)
            occurrences = {r.schedule_id: r for r in await db.scalars(select(AgentScheduleOccurrence))}
            self.assertEqual(occurrences[first].scheduled_for, due)
            self.assertEqual(occurrences[first].status, "dispatching")
            self.assertEqual(occurrences[second].status, "submitted")
            run = (await db.scalars(select(AgentRun))).one()
            self.assertEqual(run.request_id, occurrences[second].occurrence_id)
        await self.assert_jobs(run.id)
        self.assertFalse(await self.fire(datetime.now(UTC)))
        recover = schedule_service.recover_scheduled_dispatches
        self.assertEqual(await recover(), 0)
        await self.age_dispatches()
        self.assertCountEqual(await asyncio.gather(recover(), recover()), [0, 1])
        self.assertEqual(await recover(), 0)
        async with self.sessions() as db:
            key = occurrences[first].occurrence_id
            self.assertEqual((await db.get(AgentScheduleOccurrence, key)).status, "submitted")
            self.assertEqual((await db.get(AgentRunRequest, key)).status, "queued")
            self.assertEqual((await db.get(AgentRunRequest, run.request_id)).status, "dispatched")
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentRunRequest)), 2)
        await self.assert_jobs(run.id)

    async def test_queue_outage_after_commit_recovers_the_same_run(self):
        sid, due = await self.create_schedule()
        async with self.unavailable_queue():
            self.assertTrue(await self.fire(due))
        await self.assert_jobs()
        history = (await self.client.get(f"/scheduled-tasks/{sid}/occurrences")).json()
        self.assertEqual([item["status"] for item in history], ["submitted"])
        self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 0)
        self.assertEqual(await lease.recover_unclaimed_pending_runs(), 1)
        await self.assert_jobs(history[0]["run_id"])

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
        async with self.sessions() as db:
            await self.assert_jobs((await db.scalars(select(AgentRun.id))).one())

    async def test_paused_plan_and_skipped_overlaps_preserve_only_one_dispatch(self):
        sid, due = await self.create_schedule(5, query="blocked")
        async with self.reject_submission():
            with self.assertRaisesRegex(IntegrityError, "reject_input"):
                await self.fire(due)
        self.assertTrue(await self.fire(due + timedelta(minutes=5)))
        await self.age_dispatches()
        path = f"/scheduled-tasks/{sid}"
        self.assertEqual((await self.client.patch(path, json={"enabled": False})).status_code, 200)
        self.assertEqual(await schedule_service.recover_scheduled_dispatches(), 0)
        history = (await self.client.get(path + "/occurrences")).json()
        self.assertEqual([item["status"] for item in history], ["skipped", "cancelled"])
        await self.assert_jobs()
        self.assertEqual((await self.client.delete(path)).status_code, 204)
        async with self.sessions() as db:
            self.assertEqual(await db.scalar(select(func.count()).select_from(AgentScheduleOccurrence)), 0)

    async def test_stop_at_file_boundary_then_retry_remaining(self):
        first, second = await self.upload(False), await self.upload(False, name="second.txt")

        async with self.sessions() as db:
            task = await task_service.create_task(
                db, "owner", "kb", "parse", {"file_ids": [first["file_id"], second["file_id"]]}
            )
        path = "/tasks/" + task["task_id"]

        async with self.pause_at_stage("downloading"):
            self.assertEqual((await self.client.get(path)).json()["stage"], "downloading")
            response = await self.client.post(path + "/cancel")
            self.assertTrue(response.json()["cancel_requested"])
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["completed"]), ("cancelled", 1))
        retry = await self.client.post(path + "/retry")
        self.assertEqual(retry.status_code, 202)
        self.assertEqual(retry.json()["file_ids"], [second["file_id"]])
        self.assertEqual((await self.client.post(path + "/retry")).status_code, 409)
        self.assertTrue(await task_execution.work_once())
        async with self.sessions() as db:
            revisions = (await db.scalars(select(KnowledgeFile.markdown_revision))).all()
            self.assertEqual(revisions, [1, 1])

    async def test_failure_is_visible_and_claims_stop_at_limit(self):
        data, valid = await self.upload(False), await self.upload(False, name="valid.txt")
        async with self.sessions() as db:
            file = await db.get(KnowledgeFile, data["file_id"])
            await self.storage.adelete_file(self.bucket, file.original_object_name)
            task = await task_service.create_task(
                db, "owner", "kb", "parse", {"file_ids": [data["file_id"], valid["file_id"]]}
            )
            with self.assertRaisesRegex(ValueError, "未完成"):
                await task_service.create_task(db, "owner", "kb", "parse", {"file_ids": [data["file_id"]]})
        self.assertTrue(await task_execution.work_once())
        self.assertFalse(await task_execution.work_once())
        path = "/tasks/" + task["task_id"]
        detail = (await self.client.get(path)).json()
        self.assertEqual((detail["status"], detail["failed"]), ("failed", 1))
        self.assertEqual([result["success"] for result in detail["results"]], [False, True])
        error = detail["results"][0]["error"]
        self.assertTrue(error)
        async with self.sessions() as db:
            failed = await db.get(KnowledgeFile, data["file_id"])
            self.assertEqual((failed.status, failed.error_message), ("failed", error))
            self.assertEqual((await db.get(KnowledgeFile, valid["file_id"])).status, "parsed")
        retry = (await self.client.post(path + "/retry")).json()
        self.assertEqual(retry["file_ids"], [data["file_id"]])
        self.assertNotEqual(retry["task_id"], task["task_id"])
        async with self.sessions() as db:
            row = await claim_next(db)
            self.assertEqual(row.task_id, retry["task_id"])
            row.attempts = MAX_ATTEMPTS
            row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()
        self.assertFalse(await task_execution.work_once())
        self.assertEqual((await self.client.get("/tasks/" + retry["task_id"])).json()["status"], "failed")
