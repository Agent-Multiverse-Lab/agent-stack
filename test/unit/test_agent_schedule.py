"""定时计划的请求与时间计算。"""

import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from backend.infrastructure.database.models import AgentSchedule
from backend.services.agent_service import schedules as schedule_service
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.schedules import ScheduleCreate, ScheduleUpdate


class ScheduleTests(unittest.TestCase):
    def test_aware_datetime_and_interval(self):
        for start, minutes in [("2027-01-02T09:00:00", 30), ("2027-01-02T09:00:00+08:00", 0)]:
            with self.assertRaises(ValidationError):
                ScheduleCreate(thread_id="t", query="hello", start_at=start, interval_minutes=minutes)
        due = datetime.now(UTC)
        self.assertEqual(
            schedule_service._next_fire(due, 5, due + timedelta(minutes=13)), due + timedelta(minutes=15)
        )
        self.assertIsNone(schedule_service._next_fire(due, None, due))

    def test_patch_rejects_invalid_times_fields_and_rebinding(self):
        for fields in (
            {"start_at": "2027-01-02T09:00:00"}, {"interval_minutes": 0}, {"interval_minutes": 525601},
            {"query": "  "}, {"model_spec": " "}, {"name": "x" * 256}, {"thread_id": "other"},
            {"uid": "other"}, {"agent_id": "other"}, {"next_fire_at": None},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                ScheduleUpdate(**fields)


class ScheduleUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = AsyncMock()
        self.due = datetime.now(UTC) + timedelta(hours=1)
        self.row = AgentSchedule(
            schedule_id="s", uid="u", thread_id="t", agent_id="a", model_spec="provider:model",
            query="old", interval_minutes=15, enabled=False, next_fire_at=self.due, last_request_id="previous",
        )
        self.get = self.enterContext(patch.object(schedule_service, "get_schedule", return_value=self.row))
        self.pending = self.enterContext(patch.object(schedule_service, "has_pending_dispatch", return_value=False))
        self.target = self.enterContext(patch.object(schedule_service, "validate_target", return_value=SimpleNamespace(agent_id="a")))

    async def update(self, **fields):
        return await schedule_service.update_schedule(self.db, "u", "s", ScheduleUpdate(**fields))

    async def test_preserves_omitted_values_and_clears_explicit_nulls(self):
        row = await self.update(name="  日报  ", query="  new  ")
        self.get.assert_awaited_once_with(self.db, "u", "s", lock=True)
        self.target.assert_awaited_once_with(self.db, "t", "u", "provider:model")
        self.assertEqual((row.name, row.query, row.interval_minutes, row.next_fire_at), ("日报", "new", 15, self.due))
        self.assertFalse(row.enabled)
        row = await self.update(name=None, model_spec=None, interval_minutes=None)
        self.target.assert_awaited_with(self.db, "t", "u", None)
        self.assertEqual((row.name, row.model_spec, row.interval_minutes), (None, None, None))
        self.assertEqual((row.query, row.last_request_id), ("new", "previous"))

    async def test_invalid_edits_never_commit(self):
        for fields in ({}, {"query": None}, {"enabled": None}, {"start_at": None}, {"start_at": self.due - timedelta(days=1)}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                await self.update(**fields)
        self.target.side_effect = LookupError("会话不存在")
        with self.assertRaises(LookupError):
            await self.update(query="new")
        self.assertEqual(self.row.query, "old")
        self.db.commit.assert_not_awaited()

    async def test_edit_during_dispatch_conflicts_but_pause_still_works(self):
        self.pending.return_value = True
        self.row.enabled = True
        with self.assertRaises(AgentRunConflictError):
            await self.update(query="new")
        self.assertEqual(self.row.query, "old")
        await schedule_service.set_enabled(self.db, "u", "s", False)
        self.assertFalse(self.row.enabled)
        self.target.assert_not_awaited()
        self.db.execute.assert_awaited_once()
        self.db.commit.assert_awaited_once()

    async def test_resume_skips_missed_intervals_and_requires_new_time_for_ended_plan(self):
        self.row.next_fire_at = self.due - timedelta(minutes=80)
        row = await self.update(enabled=True)
        self.assertEqual(row.next_fire_at, self.due - timedelta(minutes=50))
        row.enabled, row.next_fire_at, row.interval_minutes = False, None, None
        with self.assertRaises(ValueError):
            await self.update(enabled=True)
        row = await self.update(start_at=self.due, enabled=True)
        self.assertTrue(row.enabled)
        self.assertEqual(row.next_fire_at, self.due)
