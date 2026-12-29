"""用真实工作区与对象存储验证用户可读取的文件内容和访问范围。"""

from uuid import uuid4

from test.e2e.api.sessions import create_session

WORKSPACE = "/api/sandbox/workspace"
FILES = "/api/v1/agents/files"
BASES = "/api/knowledge/bases"


def _upload(client, thread, content):
    name = f"{uuid4().hex}.txt"
    result = client.post(
        WORKSPACE + "/upload", data={"thread_id": thread}, files={"file": (name, content, "text/plain")},
    ).raise_for_status().json()
    assert result["path"] == "/workspace/" + name
    return {"thread_id": thread, "path": result["path"]}


def test_edit_conflict_retains_saved_version_then_rename_and_delete(client):
    target = _upload(client, create_session(client), b"draft")
    original = client.get(WORKSPACE + "/content", params=target).raise_for_status().json()
    assert original["content"] == "draft"
    update = {**target, "previous_content": original["content"], "content": "已校对"}
    assert client.put(WORKSPACE + "/content", json=update).status_code == 204
    stale = client.put(WORKSPACE + "/content", json={**update, "content": "过期修改"})
    assert stale.status_code == 409 and stale.json()["detail"] == "File changed. Reopen it before saving"
    name = f"{uuid4().hex}.txt"
    moved = client.post(WORKSPACE + "/rename", json={**target, "name": name}).raise_for_status().json()
    assert moved["path"] == "/workspace/" + name
    assert client.get(WORKSPACE + "/download", params=target).status_code == 404
    renamed = {**target, "path": moved["path"]}
    assert client.get(WORKSPACE + "/download", params=renamed).raise_for_status().content == "已校对".encode()
    assert client.delete(WORKSPACE + "/file", params=renamed).status_code == 204
    assert client.get(WORKSPACE + "/content", params=renamed).status_code == 404


def test_workspace_is_private_even_with_known_session_and_path(client, other):
    data = uuid4().bytes
    target = _upload(client, create_session(client), data)
    assert other.get(WORKSPACE + "/download", params=target).status_code == 404
    assert other.delete(WORKSPACE + "/file", params=target).status_code == 404
    assert client.get(WORKSPACE + "/download", params=target).raise_for_status().content == data


def test_attachment_rename_and_deletion_preserve_saved_workspace_copy(client, other):
    data = "附件正文".encode()
    uploaded, = client.post(FILES, files={"files": ("notes.txt", data, "text/plain")}).raise_for_status().json()
    path = FILES + "/" + uploaded["file_id"]
    assert other.get(path + "/download").status_code == 404
    assert other.delete(path).status_code == 404
    name = f"{uuid4().hex}.txt"
    client.patch(path, json={"file_name": name}).raise_for_status()
    listed = client.get(FILES, params={"q": name}).raise_for_status().json()["items"]
    assert [(row["file_id"], row["file_name"]) for row in listed] == [(uploaded["file_id"], name)]
    assert client.get(path + "/download").raise_for_status().content == data
    body = {"thread_id": create_session(client), "file_id": uploaded["file_id"], "destination": "/workspace", "name": name}
    saved = client.post(WORKSPACE + "/save-as", json=body).raise_for_status().json()
    assert client.post(WORKSPACE + "/save-as", json=body).status_code == 409
    assert client.delete(path).status_code == 204
    assert client.get(path + "/download").status_code == 404
    params = {"thread_id": body["thread_id"], "path": saved["path"]}
    assert client.get(WORKSPACE + "/download", params=params).raise_for_status().content == data


def test_knowledge_document_round_trip_and_owner_boundaries(client, other):
    base = client.post(BASES, json={"name": "项目资料-" + uuid4().hex}).raise_for_status().json()
    path = BASES + "/" + base["kb_id"]
    content = "文档原文".encode()
    files = path + "/files"
    doc = client.post(
        files, data={"auto_parse": "false"}, files={"file": ("report.md", content, "text/markdown")},
    ).raise_for_status().json()
    assert doc["task_id"] is None
    assert [row["file_id"] for row in client.get(files).raise_for_status().json()] == [doc["file_id"]]
    item = files + "/" + doc["file_id"]
    assert other.get(item + "/download").status_code == 404
    assert other.delete(item).status_code == 404
    assert client.get(item + "/download").raise_for_status().content == content
    client.delete(item).raise_for_status()
    assert client.get(item + "/download").status_code == 404
    assert client.get(files).raise_for_status().json() == []
    client.delete(path).raise_for_status()
    assert client.get(path).status_code == 404
