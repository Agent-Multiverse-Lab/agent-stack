"""给定已读出的队头和运行快照，验证队列是否允许继续派发。"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.infrastructure.database.models import AgentInput, AgentRun
from backend.services.agent_service.execution.queue_control import get_thread_queue_state


def queue_state(head, *, active=None, waiting=None, paused=False, latest=None):
    runs = SimpleNamespace(get_latest_top_level_for_thread=AsyncMock(return_value=latest))
    return asyncio.run(
        get_thread_queue_state(
            db=None,
            uid="alice",
            thread_id="chat",
            head=head,
            head_loaded=True,
            active_run=active,
            active_run_loaded=True,
            pending_interaction=waiting,
            pending_interaction_loaded=True,
            queue_paused=paused,
            run_repo=runs,
        )
    )


@pytest.mark.parametrize(
    ("queued", "running", "waiting", "paused", "expected"),
    [
        (False, True, True, True, {"status": "idle"}),
        (True, True, True, True, {"status": "running"}),
        (True, False, True, True, {"status": "interrupted", "blocking_run_id": "ask"}),
        (True, False, False, True, {"status": "paused", "can_continue": True}),
        (True, False, False, False, {"status": "ready"}),
    ],
)
def test_queue_prioritizes_empty_head_then_active_run_then_interaction(queued, running, waiting, paused, expected):
    state = queue_state(
        AgentInput() if queued else None,
        active=AgentRun(id="active") if running else None,
        waiting=AgentRun(id="ask") if waiting else None,
        paused=paused,
    )
    assert state.model_dump(exclude_none=True) == {"can_continue": False, **expected}


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_only_inputs_already_queued_at_failure_need_explicit_continuation(status):
    # SQLite 的无时区时间和带偏移量的运行时间表示同一时刻。
    finished = datetime.fromisoformat("2026-12-10T08:00:00+08:00")
    run = AgentRun(id="previous", agent_status=status, finished_at=finished)
    boundary = finished.astimezone(UTC).replace(tzinfo=None)

    blocked = queue_state(AgentInput(created_at=boundary), latest=run)
    newer = queue_state(AgentInput(created_at=boundary + timedelta(microseconds=1)), latest=run)

    assert blocked.model_dump() == {"status": "paused", "paused_reason": status, "blocking_run_id": "previous", "can_continue": True}
    assert newer.model_dump(exclude_none=True) == {"status": "ready", "can_continue": False}


def test_missing_failure_timestamp_cannot_silently_unblock_a_queue():
    with pytest.raises(RuntimeError, match="finished_at.*run-42"):
        queue_state(AgentInput(), latest=AgentRun(id="run-42", agent_status="failed"))
