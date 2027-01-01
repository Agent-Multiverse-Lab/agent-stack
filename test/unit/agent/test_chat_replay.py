"""验证本地回放兼容客户端实际读取的普通消息、分片与工具参数。"""

import json

import httpx
from httpx_sse import connect_sse

from test.support.chat_replay import replay_server


def test_chat_responses_preserve_model_text_and_final_frame():
    request = {"model": "example", "messages": [{"role": "user", "content": "hello"}]}
    with replay_server() as server, httpx.Client(base_url=server.url, trust_env=False) as client:
        assert client.post("other", json=request).status_code == 404
        reply = client.post("chat/completions", json=request).raise_for_status().json()
        assert reply["model"] == "example"
        assert reply["choices"][0]["message"] == {"role": "assistant", "content": "回放完成"}
        with connect_sse(client, "POST", "chat/completions", json={**request, "stream": True}) as source:
            frames = list(source.iter_sse())
        assert frames[-1].data == "[DONE]"
        chunks = [frame.json() for frame in frames[:-1]]
        assert len({chunk["id"] for chunk in chunks}) == 1
        parts = [chunk["choices"][0] for chunk in chunks]
        assert [part["delta"] for part in parts] == [
            {"role": "assistant"}, {"content": "回放"}, {"content": "完成"}, {},
        ]
        assert parts[-1]["finish_reason"] == "stop"


def test_stream_indexes_tools_without_mutating_the_script():
    calls = [
        {"id": f"call_{i}", "type": "function", "function": {"name": "lookup", "arguments": json.dumps({"index": i})}}
        for i in range(2)
    ]
    with replay_server() as server, httpx.Client(base_url=server.url, trust_env=False) as client:
        server.reply = lambda body: {"tool_calls": calls}
        with connect_sse(client, "POST", "chat/completions", json={"model": "chat", "stream": True}) as source:
            frames = list(source.iter_sse())
        assert frames[1].json()["choices"][0]["delta"]["tool_calls"] == [dict(call, index=i) for i, call in enumerate(calls)]
        assert frames[2].json()["choices"][0]["finish_reason"] == "tool_calls"
        assert all("index" not in call for call in calls)
