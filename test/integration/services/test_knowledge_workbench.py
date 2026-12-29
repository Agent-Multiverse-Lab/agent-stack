"""知识库工作台的 HTTP、PostgreSQL 与 MinIO 集成测试。"""

import asyncio
import importlib
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import func, select, text

from backend.infrastructure.database.models import Department, KnowledgeBase, KnowledgeChunk, KnowledgeCleanup, KnowledgeEmbeddingBinding, KnowledgeFile, KnowledgeIdentity, KnowledgeImport, KnowledgeStage, User
from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service import task_execution
from test.integration.services.task_case import TaskCase

KB = "/knowledge/knowledge-bases/kb"
DOC = KB + "/documents"
UPLOAD = "/knowledge/files/upload?kb_id=kb"


class WorkbenchTests(TaskCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        async with self.sessions.begin() as db:
            db.add_all([Department(name="一部"), Department(name="二部")])
            db.add_all([User(uid=u, email=u + "@test", password_hash="test") for u in ["reader", "manager", "outsider"]])
            await db.flush()
            db.add_all([KnowledgeIdentity(uid="manager", role="admin", department_id=1), KnowledgeIdentity(uid="reader", role="user", department_id=1), KnowledgeIdentity(uid="owner", role="admin", department_id=2)])

    def use_embedding(self):
        self.embedding = SimpleNamespace(dimension=2, embed_texts=AsyncMock(side_effect=lambda lines: [[1.0, 0.0] for line in lines]), embed_query=AsyncMock(return_value=[1.0, 0.0]))
        self.enterContext(patch.object(service, "_create_embedding_service", AsyncMock(return_value=(self.embedding, "test:embed", 8))))

    def use_index(self):
        self.use_embedding()
        self.store = AsyncMock()
        self.store.search.return_value = []
        self.store.search_entities.return_value = []
        self.enterContext(patch.object(service, "_get_knowledge", return_value=self.store))
        self.graph = AsyncMock()
        self.enterContext(patch.object(service, "get_graph_store", return_value=self.graph))

    async def staged(self, name="a.md", content=b"alpha\nbeta"):
        resp = await self.client.post(UPLOAD, files={"file": (name, content)})
        assert resp.status_code == 200, resp.text
        return resp.json()["stage_id"]

    async def indexed(self):
        self.use_index()
        file_id = await self.staged()
        result = await self.client.post(DOC, json={"items": [file_id], "params": {"auto_index": True, "chunk_preset_id": "separator"}})
        assert result.status_code == 200, result.text
        assert await task_execution.work_once()
        job = await self.client.get(KB + "/jobs/" + result.json()["job_id"])
        assert job.json()["status"] == "completed", job.text
        return file_id

    async def test_concurrent_receipt_and_manifest(self):
        key = await self.staged()
        data = {"items": [key], "import_id": "i", "params": {"source_path": "A/B/a.md"}}
        a, b = await asyncio.gather(*(self.client.post(DOC + "/add", json=data) for _ in range(2)))
        assert a.status_code == b.status_code == 200, (a.text, b.text)
        assert a.json() == b.json()
        assert (await self.client.post(DOC, json=data)).status_code == 409
        async with self.sessions() as db:
            for model in [KnowledgeImport, KnowledgeFile]:
                assert await db.scalar(select(func.count()).select_from(model)) == 1
            assert (await db.get(KnowledgeFile, key)).folder_id
        second = await self.staged()
        assert (await self.client.post(DOC, json={"items": [second], "params": {"source_path": "../bad.md"}})).status_code == 422
        async with self.sessions() as db:
            stage = await db.get(KnowledgeStage, second)
            await self.storage.aupload_file(self.bucket, stage.object_name, b"changed", stage.content_type)
        assert (await self.client.post(DOC, json={"items": [second]})).status_code == 409

    async def test_department_and_revocation(self):
        key = await self.staged()
        dept = {"access_level": "department", "department_ids": [1]}
        share = {"version": 2, "read_scope": dept, "manage_scope": dept}

        async def change(value):
            return await self.client.put(KB, json={"name": "Test", "share_config": value})

        saved = await change(share)
        assert saved.status_code == 200, saved.text
        assert saved.json()["knowledge_base"]["share_config"]["read_scope"]["department_ids"] == [1, 2]
        self.uid = "reader"
        available = "/knowledge/knowledge-bases/accessible"
        assert (await self.client.get(available)).json()["knowledge_bases"][0]["kb_id"] == "kb"
        assert (await self.client.get(KB, headers={"X-Role": "admin"})).status_code == 403
        assert (await self.client.get("/evaluation/knowledge-bases/kb/datasets")).status_code == 403
        assert (await change(None)).status_code == 403
        self.uid = "manager"
        assert (await self.client.get(KB)).json()["permission"] == "manage"
        assert (await self.client.post(DOC, json={"items": [key]})).status_code == 404
        assert (await self.client.post(KB + "/folders", json={"name": "A"})).status_code == 200
        self.uid = "owner"
        assert (await change({**share, "manage_scope": {"access_level": "global"}})).status_code == 422
        assert (await change(None)).status_code == 200
        for user in ("reader", "manager", "outsider"):
            self.uid = user
            assert (await self.client.get(available)).json()["knowledge_bases"] == []
            assert (await self.client.get(KB)).status_code == (404 if user == "manager" else 403)
            assert (await self.client.get("/knowledge/bases/kb/files")).status_code == 404
            assert (await self.client.get(DOC)).status_code == (404 if user == "manager" else 403)

    async def test_auto_index_source_and_edit(self):
        key = await self.indexed()
        url = DOC + "/" + key
        resp = await self.client.get(url)
        assert resp.status_code == 200, resp.text
        rows = resp.json()["chunks"]
        assert [r["source"]["start_line"] for r in rows] == [1, 2]
        assert rows[1]["source"]["start_char_pos"] == 6
        gen = rows[0]["source"]["generation"]
        async with self.sessions() as db:
            document = await db.get(KnowledgeFile, key)
            self.assertEqual((document.status, document.index_generation), ("indexed", gen))
            chunks = (await db.scalars(select(KnowledgeChunk).where(
                KnowledgeChunk.file_id == key,
            ).order_by(KnowledgeChunk.chunk_index))).all()
            self.assertEqual([(c.chunk_id, c.generation, c.location["file_id"]) for c in chunks],
                             [(f"{key}:{i}", gen, key) for i in range(2)])
            binding = await db.get(KnowledgeEmbeddingBinding, ("owner", "kb"))
            self.assertEqual((binding.embedding_model_spec, binding.embedding_dimension, binding.embedding_batch_size),
                             ("test:embed", 2, 8))
        assert (await self.client.get(url + "/open?offset=1&limit=1")).json()["content"].endswith("beta")
        assert (await self.client.post(url + "/find", json={"patterns": ["BeTa"]})).json()["total_matches"] == 1
        assert (await self.client.post(url + "/markdown", json={"expected_revision": 1, "markdown": "changed"})).status_code == 200
        assert (await self.client.get(url + "/open?generation=" + gen)).status_code == 409
        async with self.sessions() as db:
            assert not await db.scalar(select(KnowledgeChunk))

    async def test_index_failed_and_retry(self):
        self.use_index()
        self.store.build_file_index.side_effect = RuntimeError("storage unavailable")
        key = await self.staged()
        await self.client.post(DOC, json={"items": [key], "params": {"auto_index": True}})
        await task_execution.work_once()
        assert self.store.build_file_index.await_count == 3
        async with self.sessions() as db:
            assert (await db.get(KnowledgeFile, key)).status == "parsed"
            assert await db.scalar(select(KnowledgeChunk))
        assert (await self.client.get(DOC + "/" + key)).json()["chunks"] == []
        self.store.build_file_index.side_effect = None
        assert (await self.client.post(DOC + "/index", json={"file_ids": [key]})).status_code == 202
        await task_execution.work_once()
        assert (await self.client.get(DOC + "/" + key)).json()["chunks"]

    async def test_graph_resume_and_fusion(self):
        key = await self.indexed()
        root = KB + "/graph-build"
        model = AsyncMock()
        answer = SimpleNamespace(content='{"relations":[{"source":{"text":"A"},"target":{"text":"B"},"label":"uses","text":"uses"}]}')
        model.ainvoke.side_effect = [answer, *([ValueError("bad chunk")] * 3), answer]
        self.enterContext(patch.object(service, "load_chat_model", AsyncMock(return_value=model)))
        payload = {"extractor_type": "llm", "extractor_options": {"model_spec": "test:model"}}
        assert (await self.client.post(root + "/config", json=payload)).status_code == 200
        payload["extractor_options"]["schema"] = "实体和关系"
        assert (await self.client.post(root + "/config", json=payload)).json()["config"]["updated_by"] == "owner"
        assert (await self.client.post(root + "/config", json={**payload, "extractor_type": "other"})).status_code == 409
        assert (await self.client.post(root + "/index", json={"file_id": key})).status_code == 202
        await task_execution.work_once()
        assert (await self.client.get(root + "/status")).json()["failed"] == 1
        assert (await self.client.post(root + "/reconcile", json={"mode": "failed"})).status_code == 202
        await task_execution.work_once()
        assert model.ainvoke.await_count == 5
        assert self.store.upsert_entities.await_count == 2
        assert (await self.client.get("/graph/stats?kb_id=kb")).json()["data"]["total_nodes"] == 4
        assert (await self.client.get("/graph/list")).json()["data"][0]["id"] == "kb"
        assert (await self.client.get("/graph/labels?kb_id=kb")).json()["data"]["labels"]
        seed = self.store.upsert_entities.await_args_list[1].kwargs["rows"][0]["id"]
        self.store.search_entities.return_value = [{"id": seed, "distance": 0.9}]
        result = await self.client.post(KB + "/query", json={"query": "A", "meta": {"use_graph_retrieval": True}})
        assert result.status_code == 200, result.text
        assert result.json()["result"][0]["fusion_sources"] == ["graph"]
        clear = await self.client.post(root + "/files/" + key + "/clear")
        assert clear.status_code == 200, clear.text
        assert (await self.client.post(root + "/index", json={"file_id": key})).status_code == 409
        assert (await self.client.post(root + "/reset", json={})).status_code == 409
        await task_execution.work_once()
        result = await self.client.get(KB + "/jobs/" + clear.json()["job_id"])
        assert result.json()["status"] == "completed", result.text
        assert (await self.client.get(root + "/status")).json()["extracted"] == 0
        assert (await self.client.get(DOC + "/" + key + "/content")).json()["lines"]
        assert (await self.client.post(root + "/reset", json={"clear_config": True})).status_code == 200
        assert (await self.client.post(root + "/index", json={"file_id": key})).status_code == 422
        assert (await self.client.get(root + "/status")).json()["indexed"] == 0

    async def test_migration(self):
        revision = importlib.import_module("migrate.versions.0045_knowledge_workbench")
        async with self.engine.begin() as conn:
            await conn.execute(text("DELETE FROM knowledge_identity"))
            await conn.execute(text("INSERT INTO knowledge_file (file_id,kb_id,original_file_name,original_object_name,content_type,file_size,status) VALUES ('legacy','kb','a.md','obj','text/plain',2,'uploaded')"))

            def migrate(sync):
                with Operations.context(MigrationContext.configure(sync)):
                    revision.downgrade()
                    revision.upgrade()

            await conn.run_sync(migrate)
            assert (await conn.execute(text("SELECT processing_params FROM knowledge_file WHERE file_id='legacy'"))).scalar_one() == {}

    async def test_dataset_and_run_lifecycle(self):
        key = await self.indexed()
        path = "/evaluation/knowledge-bases/kb"
        endpoint = path + "/datasets/upload"
        assert (await self.client.post(endpoint, files={"file": ("bad.jsonl", b"bad")}, data={"name": "bad"})).status_code == 422
        assert (await self.client.post(endpoint, files={"file": ("bad.jsonl", b'{"query":"q","gold_chunk_ids":["other:1"]}')}, data={"name": "bad"})).status_code == 404
        unknown_chunk = '{"query":"question","gold_chunk_ids":["' + key + ':99"]}'
        assert (await self.client.post(endpoint, files={"file": ("bad.jsonl", unknown_chunk.encode())}, data={"name": "bad"})).status_code == 404
        content = '{"query":"question","gold_chunk_ids":["' + key + ':0"],"gold_answer":"yes"}'
        dataset = await self.client.post(endpoint, files={"file": ("valid.jsonl", content.encode())}, data={"name": "test"})
        assert dataset.status_code == 200, dataset.text
        dataset_id = dataset.json()["dataset_id"]
        assert dataset.json()["target_count"] == 1
        assert dataset.json()["generation_job_id"] is None and not dataset.json()["can_resume"]
        data = "/evaluation/datasets/" + dataset_id
        self.uid = "outsider"
        assert (await self.client.get(data + "/download")).status_code == 403
        self.uid = "manager"
        assert (await self.client.get(data + "/download")).status_code == 404
        self.uid = "owner"
        assert (await self.client.get(data + "/download")).json()["query"] == "question"
        model = AsyncMock()
        model.ainvoke.side_effect = [SimpleNamespace(content="yes"), SimpleNamespace(content='{"score":1,"reasoning":"correct"}')]
        self.enterContext(patch("backend.services.knowledge_service.evaluation.jobs.model", AsyncMock(return_value=model)))
        async with self.sessions() as db:
            record = await db.get(KnowledgeChunk, key + ":0")
        self.store.search.return_value = [{
            "id": f"{record.generation}:0", "distance": 0.9,
            "entity": {"file_id": key, "chunk_index": 0, "chunk_id": record.chunk_id},
        }]
        job = await self.client.post(path + "/runs", json={"dataset_id": dataset_id, "model_config": {"answer_llm": "test:model"}})
        assert job.status_code == 202, job.text
        run = path + "/runs/" + job.json()["run_id"]
        assert (await self.client.delete(data)).status_code == 409
        await task_execution.work_once()
        result = await self.client.get(run)
        assert result.json()["status"] == "completed", result.text
        assert result.json()["model_config"] == {"answer_llm": "test:model", "judge_llm": "test:model"}
        assert (await self.client.get(run + "?result_filter=errors_or_low_recall")).json()["filtered"] == 0
        metrics = result.json()["report"]["metrics"]
        assert metrics["recall@1"] == metrics["answer_correctness"] == 1
        assert (await self.client.delete(run)).status_code == 200
        assert (await self.client.delete(data)).status_code == 200

    async def test_evaluation_read_scope_and_inputs(self):
        path = "/evaluation/knowledge-bases/kb"
        upload = path + "/datasets/upload"
        bad = await self.client.post(upload, files={"file": ("bad.jsonl", b'{"query":"ok"}\n{"query":"   "}')}, data={"name": "bad"})
        assert bad.status_code == 422 and "第 2 行" in bad.text
        data = {"file": ("queries.jsonl", b'{"query":"first"}\n{"query":"second"}')}
        assert (await self.client.post(upload, files=data, data={"name": "  "})).status_code == 422
        response = await self.client.post(upload, files=data, data={"name": " queries "})
        assert response.status_code == 200, response.text
        dataset_id = response.json()["dataset_id"]
        detail = path + "/datasets/" + dataset_id
        page = (await self.client.get(detail + "?page_size=1&page=2")).json()
        assert page["name"] == "queries" and page["items"][0]["query"] == "second"
        assert not page["has_gold_chunks"] and not page["has_gold_answers"]
        assert (await self.client.post(detail + "/resume")).status_code == 422
        for config in [{"judge_llm": "test:model"}, {"answer_llm": ["test:model"]}, {"answer_llm": "  "}]:
            response = await self.client.post(path + "/runs", json={"dataset_id": dataset_id, "model_config": config})
            assert response.status_code == 422, response.text
        job = await self.client.post(path + "/runs", json={"dataset_id": dataset_id, "model_config": {"file_name": "private-filter"}})
        assert job.status_code == 202, job.text
        run_url = path + "/runs/" + job.json()["run_id"]
        cancel_url = KB + "/jobs/" + job.json()["job_id"] + "/cancel"
        share = {"version": 2, "read_scope": {"access_level": "user", "user_uids": ["manager"]}}
        assert (await self.client.put(KB, json={"name": "Shared", "share_config": share})).status_code == 200
        self.uid = "manager"
        assert (await self.client.get(detail)).status_code == 200
        summary = await self.client.get(path + "/runs")
        assert summary.json()[0]["model_config"] == {} and "private-filter" not in summary.text
        assert (await self.client.get(run_url)).status_code == 200
        assert (await self.client.post(path + "/runs", json={"dataset_id": dataset_id})).status_code == 403
        assert (await self.client.post(cancel_url)).status_code == 403
        assert (await self.client.delete(run_url)).status_code == 403
        assert (await self.client.delete("/evaluation/datasets/" + dataset_id)).status_code == 403
        self.uid = "owner"
        assert (await self.client.delete(run_url)).status_code == 409
        assert (await self.client.post(cancel_url)).json()["status"] == "cancelled"
        assert (await self.client.delete(run_url)).status_code == 200

    async def test_evaluation_filters_before_pagination(self):
        key = await self.indexed()
        path = "/evaluation/knowledge-bases/kb"
        lines = [
            '{"query":"unlabelled"}',
            '{"query":"wrong","gold_answer":"expected"}',
            '{"query":"missed","gold_chunk_ids":["' + key + ':0"]}',
            '{"query":"failed"}',
        ]
        upload = await self.client.post(path + "/datasets/upload", files={"file": ("queries.jsonl", "\n".join(lines).encode())}, data={"name": "queries"})
        assert upload.status_code == 200, upload.text
        model = AsyncMock()
        self.enterContext(patch("backend.services.knowledge_service.evaluation.jobs.model", AsyncMock(return_value=model)))
        self.store.search.side_effect = [[], [], [], ValueError("failed")]
        job = await self.client.post(path + "/runs", json={"dataset_id": upload.json()["dataset_id"], "model_config": {"answer_llm": "test:model"}})
        assert job.status_code == 202, job.text
        await task_execution.work_once()
        url = path + "/runs/" + job.json()["run_id"]
        answer = (await self.client.get(url + "?result_filter=answer_errors")).json()
        assert answer["filtered"] == 1 and answer["results"][0]["detail"]["query_text"] == "wrong"
        missed = (await self.client.get(url + "?result_filter=errors_or_low_recall&page_size=1&page=2")).json()
        assert missed["filtered"] == 2 and missed["results"][0]["detail"]["query_text"] == "missed"
        failed = (await self.client.get(url + "?result_filter=failed")).json()
        assert failed["filtered"] == 1 and failed["results"][0]["query"] == "failed"
        assert (await self.client.get(url + "?result_filter=success")).json()["filtered"] == 3
        model.ainvoke.assert_not_awaited()

    async def test_generated_dataset_resume(self):
        key = await self.indexed()
        path = "/evaluation/knowledge-bases/kb/datasets"
        model = AsyncMock()
        model.ainvoke.return_value = SimpleNamespace(content='{"query":"first","gold_chunk_ids":["' + key + ':0"],"gold_answer":"a"}')
        self.enterContext(patch("backend.services.knowledge_service.evaluation.jobs.model", AsyncMock(return_value=model)))
        params = {"count": 2, "llm_model_spec": "test:model", "neighbors_count": 0}
        assert (await self.client.post(path + "/generate", json={**params, "generation_mode": "graph_enhanced"})).status_code == 409
        assert (await self.client.post(path + "/generate", json={**params, "llm_model_spec": "test:missing"})).status_code == 404
        assert (await self.client.get(path)).json() == []
        result = await self.client.post(path + "/generate", json=params)
        assert result.status_code == 202, result.text
        url = path + "/" + result.json()["dataset_id"]
        pending = (await self.client.get(path)).json()[0]
        assert pending["generation_mode"] == "vector" and pending["generation_status"] == "pending"
        assert pending["generation_job_id"] == result.json()["job_id"] and not pending["can_resume"]
        assert (await self.client.post(url + "/resume")).status_code == 409
        await task_execution.work_once()
        partial = (await self.client.get(url)).json()
        assert partial["count"] == 1 and partial["target_count"] == 2
        assert partial["generation_status"] == "failed" and partial["generation_error"] and partial["can_resume"]
        assert (await self.client.post("/evaluation/knowledge-bases/kb/runs", json={"dataset_id": partial["dataset_id"]})).status_code == 409
        resumed = await self.client.post(url + "/resume")
        assert resumed.status_code == 202
        job_id = resumed.json()["job_id"]
        assert (await self.client.post(KB + "/jobs/" + job_id + "/cancel")).status_code == 200
        cancelled = (await self.client.get(url)).json()
        assert cancelled["generation_job_id"] == job_id and cancelled["generation_status"] == "cancelled" and cancelled["can_resume"]
        model.ainvoke.return_value = SimpleNamespace(content='{"query":"second","gold_chunk_ids":["' + key + ':1"],"gold_answer":"b"}')
        last = await self.client.post(url + "/resume")
        assert last.status_code == 202
        await task_execution.work_once()
        complete = (await self.client.get(url)).json()
        assert [i["query"] for i in complete["items"]] == ["first", "second"]
        assert complete["generation_status"] == "completed" and not complete["generation_error"] and not complete["can_resume"]
        assert complete["generation_job_id"] == last.json()["job_id"]
        assert (await self.client.get(path)).json() == [{k: v for k, v in complete.items() if k != "items"}]
        assert (await self.client.post(url + "/resume")).status_code == 409

    async def test_available_knowledge_types_and_creation(self):
        from cryptography.fernet import Fernet
        from pydantic import SecretStr

        from backend.configs import config

        self.addCleanup(setattr, config, "model_credential_key", config.model_credential_key)
        config.model_credential_key = SecretStr(Fernet.generate_key().decode())
        types = (await self.client.get("/knowledge/types")).json()["kb_types"]
        assert set(types) == {"milvus", "feishu"}
        assert types["feishu"]["supports_document_read"]
        for kind in ("dify", "notion"):
            response = await self.client.post("/knowledge/knowledge-bases", json={"name": kind, "kb_type": kind})
            assert response.status_code == 422
            assert response.json()["detail"][0]["loc"] == ["body", "kb_type"]
        params = {"feishu_user_token": "private-token", "feishu_space_id": "123"}
        response = await self.client.post("/knowledge/knowledge-bases", json={"name": "wiki", "kb_type": "feishu", "additional_params": params})
        assert response.status_code == 200, response.text
        assert response.json()["kb_type"] == "feishu"
        assert "private-token" not in response.text

    async def test_external_connector_and_redaction(self):
        from cryptography.fernet import Fernet
        from pydantic import SecretStr

        from backend.configs import config
        from backend.services.knowledge_service import catalog
        from backend.services.knowledge_service.connectors import DifyKB

        self.addCleanup(setattr, config, "model_credential_key", config.model_credential_key)
        config.model_credential_key = SecretStr(Fernet.generate_key().decode())
        # 用存量 Dify 库验证权限、脱敏和查询，不经过已关闭的新建入口。
        payload = catalog.BaseInput(
            name="remote",
            share_config={"version": 2, "read_scope": {"access_level": "user", "user_uids": ["reader", "manager"]}},
            additional_params={"dify_token": "private-token", "dify_dataset_id": "abcd", "dify_api_url": "https://example.org/v1"},
        )
        async with self.sessions() as db:
            settings = catalog.configure(payload, await catalog.principal(db, self.uid), "dify")
            base = await service.create_knowledge_base(db, uid=self.uid, name=payload.name, settings={**settings, "_managed": True})
            kb = base.kb_id
        path = "/knowledge/knowledge-bases/" + kb
        async with self.sessions() as db:
            assert "private-token" not in str((await db.get(KnowledgeBase, kb)).settings)
        resp = await self.client.post("/knowledge/bases/" + kb + "/files", files={"file": ("x.txt", b"x")})
        assert resp.status_code == 422
        self.uid = "reader"
        assert (await self.client.get(path)).status_code == 403
        self.uid = "manager"
        view = await self.client.get(path)
        assert view.json()["permission"] == "read"
        assert "private-token" not in view.text
        assert (await self.client.delete(path)).status_code == 403
        call = self.enterContext(patch.object(DifyKB, "_request_dify", AsyncMock(return_value={"records": [{"segment": {"id": "c", "content": "answer"}}]})))
        result = await self.client.post(path + "/query", json={"query": "hello", "meta": {}})
        assert result.json()["result"][0]["content"] == "answer", result.text
        assert call.await_args.kwargs["headers"]["Authorization"] == "Bearer private-token"

    async def test_queued_markdown_and_reparse(self):
        key = await self.indexed()
        path = DOC + "/" + key
        job = await self.client.post(path + "/markdown", json={"content": "changed", "expected_revision": 1})
        assert job.status_code == 202, job.text
        assert (await self.client.post(path + "/reparse")).status_code == 409
        await task_execution.work_once()
        assert (await self.client.get(path + "/markdown")).json()["markdown"] == "changed"
        assert (await self.client.post(path + "/markdown", json={"content": "old", "expected_revision": 1})).status_code == 409
        assert (await self.client.post(path + "/reparse")).status_code == 202
        await task_execution.work_once()
        assert "alpha" in (await self.client.get(path + "/markdown")).json()["markdown"]

    async def test_samples_and_name_filter(self):
        key = await self.indexed()
        llm = AsyncMock()
        llm.ainvoke.return_value = SimpleNamespace(content='{"questions":["What?"]}')
        self.enterContext(patch("backend.services.knowledge_service.evaluation.jobs.model", AsyncMock(return_value=llm)))
        assert (await self.client.post(KB + "/sample-questions", json={"count": 1})).status_code == 200
        assert (await self.client.get(KB + "/sample-questions")).json()["questions"] == ["What?"]
        assert (await self.client.get(DOC + "/exists?filename=A.MD")).json()["exists"]
        assert (await self.client.get(KB + "/export")).status_code == 501
        stats = (await self.client.get(KB)).json()["stats"]
        assert stats["chunk_count"] == 2 and stats["token_count"] > 0
        assert (await self.client.get(DOC + "/search")).json()["files"] == []
        assert (await self.client.get(DOC + "/search?query=other")).json()["total"] == 0
        assert (await self.client.get(DOC + "/search?query=a.md")).json()["files"][0]["file_id"] == key
        result = await self.client.post(KB + "/query", json={"query": "alpha", "meta": {"file_name": "other.md"}})
        assert result.json()["result"] == []
        self.store.search.assert_not_awaited()

    async def test_archive_resources_are_revision_scoped(self):
        from io import BytesIO
        from zipfile import ZipFile

        from PIL import Image

        archive = BytesIO()
        picture = BytesIO()
        Image.new("RGB", (1, 1)).save(picture, "PNG")
        with ZipFile(archive, "w") as z:
            z.writestr("dir/full.md", "hello\n![image](fig.png)")
            z.writestr("dir/fig.png", picture.getvalue())
        key = await self.staged("source.zip", archive.getvalue())
        await self.client.post(DOC, json={"items": [key]})
        await task_execution.work_once()
        resp = await self.client.get(DOC + "/" + key + "/markdown")
        assert resp.status_code == 200, resp.text
        url = resp.json()["markdown"].split("](")[1].split(")")[0].removeprefix("/api")
        assert (await self.client.get(url)).content == picture.getvalue()
        self.uid = "manager"
        assert (await self.client.get(url)).status_code == 404
        self.uid = "owner"
        await self.client.post(DOC + "/" + key + "/reparse")
        await task_execution.work_once()
        assert (await self.client.get(url)).status_code == 404

    async def test_auto_index_retry_without_parsing_again(self):
        self.use_index()
        key = await self.staged()
        self.embedding.embed_texts.side_effect = RuntimeError("temporary")
        job = await self.client.post(DOC, json={"items": [key], "params": {"auto_index": True}})
        await task_execution.work_once()
        task_id = job.json()["job_id"]
        self.embedding.embed_texts.side_effect = lambda lines: [[1.0, 0.0] for line in lines]
        retry = await self.client.post("/tasks/" + task_id + "/retry")
        assert retry.status_code == 202, retry.text
        await task_execution.work_once()
        doc = await self.client.get(DOC + "/" + key)
        assert doc.json()["meta"]["status"] == "indexed", doc.text
        assert doc.json()["meta"]["revision"] == 1

    async def test_directory_namespace_and_partial_import(self):
        key = await self.staged("one.md")
        await self.client.post(DOC + "/add", json={"items": [key]})
        conflict = await self.client.post(KB + "/folders", json={"name": "ONE.md"})
        assert conflict.status_code == 409, conflict.text
        x, y = await self.staged("x.md"), await self.staged("y.md")
        result = await self.client.post(DOC + "/add", json={"items": [x, y], "params": {"source_paths": {x: "ONE.MD/x.md", y: "ok/y.md"}}})
        assert result.json()["status"] == "partial_failed", result.text
        assert result.json()["failed_items"][0]["item"] == x

    async def test_office_preview_cache(self):
        import shutil
        from io import BytesIO

        from docx import Document

        if not (shutil.which("soffice") or shutil.which("libreoffice")):
            self.skipTest("LibreOffice unavailable")
        buf = BytesIO()
        doc = Document()
        doc.add_paragraph("test document")
        doc.save(buf)
        key = await self.staged("source.docx", buf.getvalue())
        await self.client.post(DOC, json={"items": [key]})
        await task_execution.work_once()
        assert "test document" in (await self.client.get(DOC + "/" + key + "/markdown")).json()["markdown"]
        url = DOC + "/" + key + "/preview"
        pdf = await self.client.get(url)
        assert pdf.content.startswith(b"%PDF-"), pdf.content[:300]
        # 删除原件后，下一次读取仍能返回已缓存的 PDF。
        async with self.sessions() as db:
            original = (await db.get(KnowledgeFile, key)).original_object_name
        await self.storage.adelete_file(self.bucket, original)
        assert (await self.client.get(url)).content == pdf.content

    async def test_unbound_stage_and_demotion(self):
        upload = await self.client.post("/knowledge/files/upload", files={"file": ("example.md", b"hello")})
        key = upload.json()["stage_id"]
        request = {"items": [key]}
        self.uid = "manager"
        assert (await self.client.post("/knowledge/knowledge-bases", json={"name": "New KB"})).status_code == 422
        base = await self.client.post("/knowledge/knowledge-bases", json={"name": "New KB", "embedding_model_spec": "test:embed"})
        assert base.status_code == 200, base.text
        kb = base.json()["kb_id"]
        path = "/knowledge/knowledge-bases/" + kb
        assert (await self.client.post(path + "/documents/add", json=request)).status_code == 404
        self.uid = "owner"
        assert (await self.client.post(DOC + "/add", json=request)).status_code == 200
        assert (await self.client.delete(DOC + "/" + key)).status_code == 200
        async with self.sessions.begin() as db:
            records = await db.scalars(select(KnowledgeCleanup).where(KnowledgeCleanup.kind == "object"))
            assert any(key in row.payload["name"] for row in records)
            (await db.get(KnowledgeIdentity, "manager")).role = "user"
        self.uid = "manager"
        assert (await self.client.delete(path)).status_code == 403
        assert (await self.client.delete("/knowledge/bases/" + kb)).status_code == 403
        assert (await self.client.post("/knowledge/files/upload", files={"file": ("x.txt", b"x")})).status_code == 403

    async def test_downgrade_refuses_workbench_data(self):
        revision = importlib.import_module("migrate.versions.0045_knowledge_workbench")
        async with self.engine.begin() as conn:

            def downgrade(sync):
                with Operations.context(MigrationContext.configure(sync)):
                    revision.downgrade()

            with self.assertRaisesRegex(RuntimeError, "已有数据"):
                await conn.run_sync(downgrade)

    async def test_persisted_query_options_and_pending(self):
        self.use_index()
        path = KB + "/query-params"
        params = {"final_top_k": 100, "recall_top_k": 200, "graph_top_k": 200, "include_distances": False, "use_reranker": False}
        assert (await self.client.put(path, json=params)).status_code == 200
        response = await self.client.get(path)
        options = {o["key"]: o["default"] for o in response.json()["params"]["options"]}
        assert {k: options[k] for k in params} == params
        assert (await self.client.put(path, json={"use_reranker": True})).status_code == 422
        key = await self.staged()
        await self.client.post(DOC + "/add", json={"items": [key]})
        assert (await self.client.post(DOC + "/parse", json=[key])).status_code == 202
        await task_execution.work_once()
        data = (await self.client.get(DOC + "/" + key + "/content")).json()
        assert data["content"] == "alpha\nbeta"
        assert data["line_location"]["reason"] == "document_not_indexed"
        assert (await self.client.post(DOC + "/index-pending")).status_code == 202
        await task_execution.work_once()
        data = (await self.client.get(DOC + "/" + key + "/content")).json()
        assert data["line_location"]["available"]
        assert data["lines"][0]["start_line"] == 1
        async with self.sessions() as db:
            record = await db.scalar(select(KnowledgeChunk).where(KnowledgeChunk.file_id == key, KnowledgeChunk.chunk_index == 0))
        self.store.search.return_value = [{"id": f"{record.generation}:{record.chunk_index}", "distance": 0.9, "entity": {"file_id": key, "chunk_index": 0, "chunk_id": key + ":0", "chunk": "external"}}]
        result = await self.client.post(KB + "/query-test", json={"query": "alpha", "meta": {"final_top_k": 1}})
        hit = result.json()[0]
        assert hit["content"] == record.content
        assert hit["metadata"]["chunk_id"] == record.chunk_id
        assert "distance" not in hit and hit["score"] == 0.9
        assert hit["metadata"]["start_line"] == 1

    async def test_tree_move_delete_and_privileged_dashboard(self):
        key = await self.indexed()
        stats = "/dashboard/stats/knowledge"
        assert (await self.client.get(stats)).status_code == 403
        async with self.sessions.begin() as db:
            (await db.get(KnowledgeIdentity, "owner")).role = "superadmin"
        result = await self.client.get(stats)
        assert result.json()["total_nodes"] == 2, result.text
        assert result.json()["file_type_distribution"] == {"Markdown": 1}

        async def folder(name):
            response = await self.client.post(KB + "/folders", json={"folder_name": name})
            return response.json()["folder_id"]

        root = await folder("Root")
        sub = await folder("Sub")

        async def move(node, parent):
            return await self.client.put(DOC + "/" + node + "/move", json={"new_parent_id": parent})

        assert (await move(sub, root)).status_code == 200
        assert (await move(root, sub)).status_code == 422
        assert (await move(key, sub)).status_code == 200
        assert (await move(sub, None)).status_code == 200
        assert (await move(sub, root)).status_code == 200
        batch = await self.client.request("DELETE", DOC + "/batch", json=[root, "missing"])
        assert batch.json()["deleted_count"] == 1, batch.text
        assert batch.json()["failed_items"][0]["doc_id"] == "missing"
        assert (await self.client.get(DOC + "/" + key)).status_code == 404
        assert (await self.client.get(DOC)).json()["folders"] == []
        async with self.sessions() as db:
            assert not await db.scalar(select(KnowledgeChunk))
            assert any(key in str(r.payload) for r in await db.scalars(select(KnowledgeCleanup)))

    @unittest.skipUnless(os.getenv("RUN_KNOWLEDGE_STORAGE_TEST") == "1", "显式启用本机存储测试")
    async def test_local_storage_roundtrip(self):
        from urllib.parse import urlsplit
        from uuid import uuid4

        from backend.configs import config
        from backend.infrastructure.storage.minio import MinioStorage
        from backend.services.knowledge_service import cleanup
        from backend.services.knowledge_service.store.milvus.milvus import MilvusKnowledge
        from backend.services.knowledge_service.store.neo4j.neo4j_store import Neo4jGraphStore

        for url in (config.milvus.uri, config.neo4j.uri, "http://" + config.minio_endpoint):
            self.assertIn(urlsplit(url).hostname, {"127.0.0.1", "localhost", "::1"})
        bucket = "kb-verify-" + uuid4().hex
        storage = MinioStorage()
        fs = storage.get_client()
        self.assertFalse(fs.bucket_exists(bucket))
        fs.make_bucket(bucket)
        self.addCleanup(fs.remove_bucket, bucket)
        self.addAsyncCleanup(storage.adelete_objects_by_prefix, bucket, "knowledge-files/")
        self.enterContext(patch.object(service, "_KNOWLEDGE_BUCKET", bucket))
        self.enterContext(patch.object(service, "get_storage", return_value=storage))
        self.use_embedding()
        store = MilvusKnowledge()
        graph = Neo4jGraphStore()
        self.addAsyncCleanup(graph._get_driver().close)
        self.addAsyncCleanup(store.milvus_client.close)
        self.enterContext(patch.object(service, "get_graph_store", return_value=graph))
        self.enterContext(patch.object(service, "_get_knowledge", return_value=store))
        model = AsyncMock()
        model.ainvoke.return_value = SimpleNamespace(content='{"relations":[{"source":{"text":"A"},"target":{"text":"B"},"label":"采购","text":"采购"}]}')
        self.enterContext(patch.object(service, "load_chat_model", AsyncMock(return_value=model)))
        response = await self.client.post("/knowledge/knowledge-bases", json={"name": "live", "embedding_model_spec": "test:embed"})
        kb = response.json()["kb_id"]
        self.assertEqual((await graph.get_graph(kb_id=kb))["nodes"], [])
        self.addAsyncCleanup(graph.delete_by_kb, kb_id=kb)
        entity_name = service._entity_collection_name("owner", kb)
        collections = [service._collection_name("owner", kb), entity_name, entity_name + "_triple"]
        for name in collections:
            self.assertFalse(await store.milvus_client.has_collection(collection_name=name))
            self.addAsyncCleanup(store.drop_collection, collection_name=name)
        path = "/knowledge/knowledge-bases/" + kb
        upload = await self.client.post("/knowledge/files/upload?kb_id=" + kb, files={"file": ("sample.md", "知识库 采购 文档".encode())})
        file_id = upload.json()["stage_id"]

        async def execute(route, body):
            task = await self.client.post(path + route, json=body)
            assert task.status_code in (200, 202), task.text
            assert await task_execution.work_once()
            result = await self.client.get(path + "/jobs/" + task.json()["job_id"])
            assert result.json()["status"] == "completed", result.text

        await execute("/documents", {"items": [file_id], "params": {"auto_index": True}})
        configured = await self.client.post(path + "/graph-build/config", json={"extractor_options": {"model_spec": "test:model"}})
        assert configured.status_code == 200, configured.text
        await execute("/graph-build/index", {"file_id": file_id})
        self.assertEqual(len((await graph.get_graph(kb_id=kb))["edges"]), 1)
        for name in collections:
            await store.milvus_client.flush(collection_name=name)
        result = await self.client.post(path + "/query-test", json={"query": "采购", "meta": {"search_mode": "hybrid", "required_terms": "采购", "use_graph_retrieval": True}})
        assert result.status_code == 200, result.text
        hit = result.json()[0]
        assert hit["fusion_sources"] == ["chunk", "graph"] and hit["source"]["start_line"] == 1
        assert (await self.client.delete(path)).status_code == 200
        with patch.object(cleanup.KnowledgeFactory, "create", return_value=store), patch.object(cleanup, "get_graph_store", return_value=graph), patch.object(cleanup, "get_storage", return_value=storage):
            async with self.sessions() as db:
                while await cleanup.cleanup_once(db):
                    pass
                assert not await db.scalar(select(KnowledgeCleanup))
        for name in collections:
            self.assertFalse(await store.milvus_client.has_collection(collection_name=name))
        self.assertEqual((await graph.get_graph(kb_id=kb))["nodes"], [])
        self.assertEqual(list(fs.list_objects(bucket)), [])

    async def test_shared_manager_jobs_and_revocation(self):
        scope = {"access_level": "user", "user_uids": ["manager"]}
        share = {"version": 2, "read_scope": scope, "manage_scope": scope}
        resp = await self.client.put(KB, json={"name": "Shared", "share_config": share})
        assert resp.status_code == 200, resp.text
        self.uid = "manager"
        key = await self.staged()
        result = await self.client.post(DOC, json={"items": [key]})
        job_id = result.json()["job_id"]
        path = KB + "/jobs/" + job_id
        assert (await self.client.get("/tasks/" + job_id)).status_code == 404
        assert (await self.client.post(path + "/cancel")).json()["status"] == "cancelled"
        retry = await self.client.post(path + "/retry")
        assert retry.status_code == 202, retry.text
        current = KB + "/jobs/" + retry.json()["job_id"]
        assert (await self.client.get(current)).json()["status"] == "pending"
        self.uid = "owner"
        assert (await self.client.put(KB, json={"name": "Shared", "share_config": None})).status_code == 200
        self.uid = "manager"
        assert (await self.client.get(current)).status_code == 404
        assert (await self.client.post(current + "/cancel")).status_code == 404
        assert (await self.client.post(path + "/retry")).status_code == 404
        self.uid = "owner"
        assert (await self.client.get(current)).json()["status"] == "pending"
