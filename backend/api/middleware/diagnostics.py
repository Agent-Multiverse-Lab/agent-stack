"""只记录框架已匹配的路由模板和计时，不收集请求或响应数据。"""

from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from time import monotonic

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.api.route_template import matched_route_path

DIAGNOSTICS_PATH = "/api/dashboard/diagnostics"


@dataclass(frozen=True)
class RequestEvent:
    time: datetime
    level: str
    method: str
    route: str
    status: int
    duration_ms: int


_events: deque[RequestEvent] = deque(maxlen=500)
_lock = Lock()


def recent_requests() -> list[RequestEvent]:
    with _lock:
        return list(_events)


class DiagnosticsMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        status = 500
        start = monotonic()

        async def observe(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, observe)
        except Exception:
            status = 500
            raise
        finally:
            route = matched_route_path(scope)
            if route and route != DIAGNOSTICS_PATH:
                level = "ERROR" if status >= 500 else "WARN" if status >= 400 else "INFO"
                event = RequestEvent(
                    datetime.now(UTC), level, scope["method"], route, status,
                    round((monotonic() - start) * 1000),
                )
                with _lock:
                    _events.append(event)
