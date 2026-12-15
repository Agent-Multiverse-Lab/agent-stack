"""用模拟的 HTTP 响应验证 SSE 客户端的请求与事件顺序。"""

import json

import httpx

from test.support.agent_stream import DEFAULT_AGENT_ID, DEFAULT_QUERY, run_smoke


def test_run_stream_contract() -> None:
    """离线复核立即派发和等待区派发都跟随服务返回的事件 URL。"""
    run = {"run_id": "r1", "stream_url": "/api/agent/runs/r1/events?thread_id=t1"}
    queued = {"request_events_url": "/api/agent/runs/requests/q1/events", "status": "queued"}

    for accepted in (run, queued):
        responses = [
            httpx.Response(200, json={"thread_id": "t1"}),
            httpx.Response(202 if accepted is queued else 200, json=accepted),
        ]
        expected_paths = ["/api/chat/thread", "/api/agent/runs"]
        if accepted is queued:
            responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
                ': ping\n\nevent: queued\ndata: {"status":"queued"}\n\n'
                f"event: run_created\ndata: {json.dumps(run)}\n\n"
            )))
            expected_paths.append(queued["request_events_url"])
        responses.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=(
            'event: end\ndata: {"run_id":"r1","thread_id":"t1","status":"completed"}\n\n'
        )))
        expected_paths.append(run["stream_url"])

        requests = []

        def respond(request):
            requests.append(request)
            return responses.pop(0)

        with httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond)) as client:
            assert run_smoke(client, DEFAULT_AGENT_ID, "test:model", DEFAULT_QUERY) == "r1"
        assert [request.url.raw_path.decode() for request in requests] == expected_paths
        assert [request.method for request in requests[:2]] == ["POST", "POST"]
        assert all(request.method == "GET" for request in requests[2:])
        assert json.loads(requests[0].content) == {"agent_id": DEFAULT_AGENT_ID, "metadata": {"model_spec": "test:model"}}
        assert json.loads(requests[1].content) == {"agent_id": DEFAULT_AGENT_ID, "thread_id": "t1", "query": DEFAULT_QUERY}
