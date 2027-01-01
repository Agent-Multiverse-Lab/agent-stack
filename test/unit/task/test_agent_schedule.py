"""定时计划的请求与时间计算。"""

import unittest
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from backend.services.agent_service import schedules as schedule_service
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
