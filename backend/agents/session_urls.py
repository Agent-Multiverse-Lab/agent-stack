"""会话回执和队列通知使用同一组流地址。"""

from urllib.parse import quote, urlencode


def run_events_url(session_id: str, run_id: str) -> str:
    return f"/api/v1/agents/sessions/{quote(session_id, safe='')}/events?{urlencode({'run_id': run_id})}"


def input_events_url(session_id: str, input_id: str) -> str:
    return f"/api/v1/agents/sessions/{quote(session_id, safe='')}/events?{urlencode({'input_id': input_id})}"
