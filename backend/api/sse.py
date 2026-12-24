"""服务端事件流的 HTTP 响应。"""

from fastapi.responses import StreamingResponse


def event_stream(events):
    return StreamingResponse(
        events, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
