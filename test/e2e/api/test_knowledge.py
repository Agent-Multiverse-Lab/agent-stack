"""在隔离的 API 和知识任务进程之间验证文档、引用和共享权限。"""

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import httpx
import pytest

from test.e2e.api.conftest import _process, _stack
from test.e2e.api.sessions import login

BASES = "/api/knowledge/knowledge-bases"
NAME = "采购手册"
QUESTION = "质保期是多久？"
SOURCE = "合同质保期为两年。"
OTHER = "验收时间为周五。"


@pytest.fixture
def provider():
    """用两个正交向量区分相邻行，只接受本机的嵌入和非流式问答请求。"""
    prompts = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/v1/embeddings" and body["model"] == "embed":
                payload = {"data": [
                    {"index": i, "embedding": [1, 0] if "质保" in text else [0, 1]}
                    for i, text in enumerate(body["input"])
                ]}
            elif self.path == "/v1/chat/completions" and body["model"] == "reply":
                prompts.append(body["messages"][-1]["content"])
                message = {"role": "assistant", "content": "两年。[1]"}
                payload = {
                    "id": "chatcmpl-local", "object": "chat.completion", "model": "reply", "created": 1,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                }
            else:
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/v1", prompts
        finally:
            httpd.shutdown()
            thread.join()


def _wait(worker, read, ready, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        assert worker.poll() is None, f"知识任务进程退出，退出码 {worker.returncode}"
        value = read()
        if ready(value):
            return value
        if time.monotonic() >= deadline:
            pytest.fail(f"等待知识任务或存储可见性超时，最后结果 {value!r}")
        time.sleep(0.25)


@pytest.fixture
def knowledge(infrastructure, tmp_path, provider):
    import psycopg

    for key in ("MILVUS_URI", "NEO4J_URI"):
        if urlsplit(os.environ[key]).hostname not in {"127.0.0.1", "localhost", "::1"}:
            pytest.fail(f"{key} 须指向本机测试实例")
    model_url, prompts = provider
    with (
        _stack(infrastructure, tmp_path) as (url, env),
        httpx.Client(base_url=url, trust_env=False, timeout=45) as owner,
        httpx.Client(base_url=url, trust_env=False, timeout=45) as reader,
    ):
        site = login(owner, env["ADMIN_EMAILS"])
        peer = login(reader)
        # 两位部门管理员都能访问工作台。跨部门访问仍须有单独的知识库授权。
        for user in (site, peer):
            owner.post("/api/admin/departments", json={
                "name": f"部门-{user['id']}", "admin_email": user["email"],
            }).raise_for_status()
        owner.post("/api/models/providers", json={
            "provider_id": "localdocs", "name": "LocalDocs", "is_enabled": True,
            "base_url": model_url, "embedding_base_url": model_url + "/embeddings", "api_key": "local-only",
            "models": [{"model_id": "embed", "category": "embedding"}, {"model_id": "reply", "category": "chat"}],
        }).raise_for_status()
        assert list(owner.get("/api/models").raise_for_status().json()["data"]) == ["localdocs"]
        kb = owner.post(BASES, json={
            "name": NAME, "embedding_model_spec": "localdocs:embed", "additional_params": {"min_score": 0.8},
        }).raise_for_status().json()["kb_id"]
        with _process("backend.worker.task_worker", env=env) as worker:
            try:
                yield owner, reader, peer["uid"], kb, worker, prompts
            finally:
                owner.delete(f"{BASES}/{kb}").raise_for_status()
                # 清理任务异步删除向量集合、图和对象。等它提交后才关闭独立数据库。
                with psycopg.connect(env["LANGGRAPH_DATABASE_URL"], autocommit=True) as db:
                    def pending():
                        return db.execute("SELECT kind, attempts FROM knowledge_cleanup").fetchall()

                    _wait(worker, pending, lambda rows: not rows)


@pytest.mark.skipif(os.getenv("RUN_KNOWLEDGE_STORAGE_TEST") != "1", reason="需要独立 Milvus 与 Neo4j")
def test_worker_publishes_citable_chunks_and_honors_revocation_and_deletion(knowledge):
    owner, reader, peer_uid, kb, worker, prompts = knowledge
    path = f"{BASES}/{kb}"
    text = f"{OTHER}\n{SOURCE}"
    staged = owner.post(
        "/api/knowledge/files/upload", params={"kb_id": kb}, files={"file": ("terms.md", text.encode())},
    ).raise_for_status().json()["stage_id"]
    document = f"{path}/documents/{staged}"
    imported = owner.post(path + "/documents", json={
        "items": [staged], "params": {"auto_index": True, "chunk_preset_id": "separator"},
    }).raise_for_status().json()
    assert imported["status"] == "queued"
    job = _wait(
        worker, lambda: owner.get(f"{path}/jobs/{imported['job_id']}").raise_for_status().json(),
        lambda data: data["status"] not in {"pending", "running"},
    )
    assert job["status"] == "completed", job
    assert job["results"] == [{"file_id": staged, "success": True, "chunk_count": 2}]
    detail = owner.get(document).raise_for_status().json()
    assert detail["meta"]["status"] == "indexed"
    assert [row["content"] for row in detail["chunks"]] == [OTHER, SOURCE]
    assert owner.get(document + "/download").raise_for_status().content == text.encode()

    def query(client):
        return client.post(path + "/query-test", json={"query": QUESTION})

    # Milvus 与 API 处在不同进程，仅等待首次写入可见。撤权与删除则必须立即生效。
    [hit] = _wait(worker, lambda: query(owner).raise_for_status().json(), bool)
    assert (hit["file_id"], hit["chunk_id"], hit["content"]) == (staged, f"{staged}:1", SOURCE)
    assert hit["source"]["generation"] == detail["meta"]["generation"]
    assert hit["source"]["start_line"] == hit["source"]["end_line"] == 2
    chat = f"/api/knowledge/bases/{kb}/chat"
    answer = owner.post(chat, json={"query": QUESTION}).raise_for_status().json()
    [prompt] = prompts
    assert SOURCE in prompt and QUESTION in prompt and OTHER not in prompt
    assert answer["answer"] == "两年。[1]"
    [citation] = answer["citations"]
    assert (citation["file_id"], citation["file_name"], citation["chunk_id"]) == (staged, "terms.md", f"{staged}:1")
    assert citation["excerpt"] == SOURCE
    for key in ("generation", "revision", "start_line", "end_line", "start_char_pos", "end_char_pos"):
        assert citation["source"][key] == hit["source"][key], key

    assert query(reader).status_code == 404
    share = {"version": 2, "read_scope": {"access_level": "user", "user_uids": [peer_uid]}}
    owner.put(path, json={"name": NAME, "share_config": share}).raise_for_status()
    [shared] = query(reader).raise_for_status().json()
    assert shared["chunk_id"] == citation["chunk_id"]
    assert reader.get(document + "/download").raise_for_status().content == text.encode()
    assert reader.delete(document).status_code == 403
    owner.put(path, json={"name": NAME, "share_config": None}).raise_for_status()
    assert query(reader).status_code == 404
    assert reader.get(document + "/download").status_code == 404
    assert query(owner).raise_for_status().json()[0]["content"] == SOURCE

    owner.delete(document).raise_for_status()
    assert owner.get(document).status_code == 404
    assert query(owner).raise_for_status().json() == []
    assert owner.post(chat, json={"query": QUESTION}).raise_for_status().json()["citations"] == []
    assert len(prompts) == 1
