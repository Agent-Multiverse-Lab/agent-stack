"""会话流地址与回放事件必须保留原始标识。"""

import json
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from backend.services.agent_service.execution.sse import format_agent_run_sse
from backend.services.agent_service.session_urls import input_events_url, run_events_url


@pytest.mark.parametrize(("build_url", "key"), [(input_events_url, "input_id"), (run_events_url, "run_id")])
def test_stream_address_encodes_session_and_cursor_as_separate_components(build_url, key):
    session = "会话/1?#"
    cursor = "a+b &run_id=other#tail"
    url = urlsplit(build_url(session, cursor))

    assert url.path.split("/")[:5] == ["", "api", "v1", "agents", "sessions"]
    segment, endpoint = url.path.split("/")[5:]
    assert (unquote(segment), endpoint) == (session, "events")
    assert parse_qs(url.query) == {key: [cursor]}
    assert not url.fragment


def test_output_keeps_multiline_text_in_one_frame_and_uses_envelope_identity():
    text = "第一行\n\nevent: another\r\n第二行"
    payload = {"type": "wrong", "scope": "other", "run_id": "wrong", "thread_id": "wrong", "created_at": "wrong", "delta": text}
    event = "agent.session.turn.output_text.delta"
    envelope = {"event_type": event, "run_id": "r", "thread_id": "t", "created_at": "2026-12-20T00:00:00Z", "payload": payload}

    frame = format_agent_run_sse("42-1", envelope)

    event_id, name, data, blank, end = frame.split("\n")
    assert (event_id, name, blank, end) == ("id: 42-1", f"event: {event}", "", "")
    assert data.startswith("data: ")
    assert json.loads(data[6:]) == {"type": event, "scope": "agent_run", "run_id": "r", "thread_id": "t", "created_at": "2026-12-20T00:00:00Z", "delta": text}
    assert payload["run_id"] == "wrong"
