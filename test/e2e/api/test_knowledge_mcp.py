"""通过实际 API 进程和临时数据库验证知识库 MCP 的启动、单库授权与撤销。"""

from uuid import uuid4


def test_knowledge_mcp_key_lifecycle(client):
    base = client.post("/api/knowledge/bases", json={"name": "MCP-" + uuid4().hex}).raise_for_status().json()
    path = "/api/knowledge/bases/" + base["kb_id"]
    keys = path + "/mcp-keys"
    issued = client.post(keys, json={"name": "offline", "ttl_days": 1}).raise_for_status().json()
    headers = {"Accept": "application/json, text/event-stream"}
    request = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "list_kbs", "arguments": {}},
    }
    # 客户端自带的网页登录令牌不能用于单库接入。
    assert client.post("/api/mcp", headers=headers, json=request).status_code == 401
    headers["Authorization"] = "Bearer " + issued["token"]
    response = client.post("/api/mcp", headers=headers, json=request).raise_for_status()
    assert "mcp-session-id" not in response.headers
    result = response.json()["result"]
    assert not result["isError"]
    assert [kb["kb_id"] for kb in result["structuredContent"]["knowledge_bases"]] == [base["kb_id"]]

    client.delete(f"{keys}/{issued['id']}").raise_for_status()
    assert client.post("/api/mcp", headers=headers, json=request).status_code == 401
    client.delete(path).raise_for_status()
