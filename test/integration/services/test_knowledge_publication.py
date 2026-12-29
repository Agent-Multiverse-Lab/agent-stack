"""用独立 PostgreSQL 会话交错 API、worker 和外部存储返回的时序。"""

import asyncio
import importlib
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from langgraph.runtime import Runtime
from sqlalchemy import select, text

from backend.infrastructure.database.models import (
    AgentRun,
    AgentSession,
    AgentSessionRelation,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeCleanup,
    KnowledgeEmbeddingBinding,
    KnowledgeFile,
    KnowledgeFolder,
    KnowledgeTask,
    ModelProvider,
    User,
)
from backend.services.agent_service.base_context import BaseContext
from backend.services.extension_service.tools.builtin import knowledge as tools
from backend.services.knowledge_service import cleanup, task_execution
from backend.services.knowledge_service import operations as knowledge
from backend.services.knowledge_service.repositories import KnowledgeBaseRepository
from backend.services.knowledge_service.repositories.task_repository import MAX_ATTEMPTS, LeaseLost, TaskLease, claim_next
from test.integration.services.task_case import TaskCase

BASE = "/knowledge/bases/kb"
FILES = BASE + "/files"
TASKS = BASE + "/tasks"


class PublicationTests(TaskCase):
    @contextmanager
    def missing_bucket(self):
        # 对象服务仍可访问，但清理请求的目标桶不存在。
        knowledge._KNOWLEDGE_BUCKET = self.bucket + "-missing"
        try:
            yield
        finally:
            knowledge._KNOWLEDGE_BUCKET = self.bucket

    async def test_settings_patch_preserves_new_fields_and_rejects_stale_writes(self):
        path = BASE + "/settings"
        current = (await self.client.get(path)).json()
        self.assertEqual(current["settings"]["search_mode"], "vector")
        payload = {
            "name": "Knowledge",
            "settings_revision": current["settings_revision"],
            "settings": {"search_mode": "hybrid", "bm25_weight": 0.6, "required_terms": "采购"},
        }
        saved = await self.client.post(path, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        legacy = await self.client.post(path, json={"name": "Knowledge", "settings": {"top_k": 3}})
        settings = legacy.json()["settings"]
        self.assertEqual((settings["top_k"], settings["bm25_weight"], settings["search_mode"]), (3, 0.6, "hybrid"))
        self.assertEqual((await self.client.post(path, json=payload)).status_code, 409)
        self.assertEqual((await self.client.post(BASE + "/search", json={"query": "test", "options": {"file_ids": ["foreign"]}})).status_code, 404)

    async def test_model_selected_at_creation_is_locked_before_first_index(self):
        response = await self.client.post("/knowledge/bases", json={"name": "Bound", "embedding_model_spec": "test:embed"})
        self.assertEqual(response.status_code, 200, response.text)
        key = response.json()["kb_id"]
        async with self.sessions() as db:
            self.assertCountEqual([row.kb_id for row in await knowledge.list_knowledge_bases(db, uid="owner")], ["kb", key])
            with self.assertRaisesRegex(LookupError, "知识库不存在"):
                await knowledge.get_knowledge_base(db, uid="unrelated", kb_id=key)
        path = f"/knowledge/bases/{key}/settings"
        settings = (await self.client.get(path)).json()
        self.assertEqual(settings["embedding_model_spec"], "test:embed")
        self.assertTrue(settings["embedding_available"])
        async with self.sessions.begin() as db:
            provider = await db.scalar(select(ModelProvider).where(ModelProvider.provider_id == "test"))
            provider.enabled_models = [{"model_id": "model"}]
        self.assertFalse((await self.client.get(path)).json()["embedding_available"])
        changed = await self.client.post(path, json={"name": "Bound", "settings": {"embedding_model_spec": "test:wrong"}})
        self.assertEqual(changed.status_code, 422)
        self.uid = "unrelated"
        self.assertEqual((await self.client.get(path)).status_code, 404)

    async def test_concurrent_names_and_folder_removed_during_upload(self):
        first, second = await asyncio.gather(
            *[self.client.post("/knowledge/bases", json={"name": name}) for name in ("new", " new ")]
        )
        self.assertCountEqual([first.status_code, second.status_code], [200, 409])
        folder_url = BASE + "/folders"
        folder = (await self.client.post(folder_url, json={"name": "d"})).json()["folder_id"]

        # 发布需要锁定知识库。在事务持锁期间等待原件落入 MinIO，然后移除目录。
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            with ExitStack() as recovery:
                async with self.sessions.begin() as db:
                    await db.get(KnowledgeBase, "kb", with_for_update=True)
                    upload = group.create_task(self.client.post(
                        FILES, files={"file": ("new.txt", b"ok")}, data={"folder_id": folder},
                    ))
                    fs = self.storage.get_client()
                    while not (objects := await asyncio.to_thread(lambda: list(fs.list_objects(self.bucket, recursive=True)))):
                        if upload.done():
                            self.fail(upload.result().text)
                        await asyncio.sleep(0.01)
                    await db.delete(await db.get(KnowledgeFolder, folder))
                    self.assertEqual(len(objects), 1)
                    # 在释放库锁之前让桶失效，验证删除失败后的补偿记录。
                    recovery.enter_context(self.missing_bucket())
                self.assertEqual((await upload).status_code, 404)
        async with self.sessions() as db:
            row = (await db.scalars(select(KnowledgeCleanup))).one()
            self.assertEqual((row.kind, row.payload["name"]), ("object", objects[0].object_name))
            self.assertTrue(await cleanup.cleanup_once(db))
        self.assertEqual(list(fs.list_objects(self.bucket)), [], "上传失败后应清理原件")
        self.assertEqual((await self.client.get(FILES)).json(), [])
        self.assertEqual((await self.client.get(TASKS)).json(), [])

    async def test_same_file_name_and_concurrent_moves(self):
        first, second = await asyncio.gather(
            *[
                self.client.post(FILES, files={"file": ("source.txt", b"ok")}, data={"auto_parse": "false"})
                for _ in range(2)
            ]
        )
        self.assertCountEqual([first.status_code, second.status_code], [200, 409])
        other = await self.upload(False, "other.txt")
        files = (await self.client.get(FILES)).json()
        moves = await asyncio.gather(
            *[
                self.client.post(f"{FILES}/{file['file_id']}/metadata", json={"name": "same.txt"})
                for file in files
            ]
        )
        self.assertCountEqual([r.status_code for r in moves], [200, 409])
        self.assertIn(other["file_id"], [item["file_id"] for item in files])
        self.assertEqual(len({r["original_file_name"] for r in (await self.client.get(FILES)).json()}), 2)

    async def test_batch_snapshot_and_explicit_selection_have_distinct_matches(self):
        files = [await self.upload(False, name) for name in ("one.txt", "two.txt")]
        ids = [item["file_id"] for item in files]
        answers = await asyncio.gather(
            *[
                self.client.post(TASKS, json={"operation": "parse", "file_ids": order})
                for order in (ids, ids[::-1])
            ]
        )
        self.assertEqual([r.status_code for r in answers], [202, 202])
        self.assertEqual(answers[0].json()["task_id"], answers[1].json()["task_id"])
        self.assertEqual((await self.client.post(f"{FILES}/{ids[0]}/parse")).status_code, 409)
        self.assertEqual(
            (await self.client.post(TASKS, json={"operation": "delete", "file_ids": ids})).status_code, 409
        )

        third = await self.upload(False, "third.txt")
        pending = TASKS + "/pending/parse"
        batches = await asyncio.gather(self.client.post(pending), self.client.post(pending))
        self.assertEqual(batches[0].json()["file_ids"], [third["file_id"]])
        fourth = await self.upload(False, "fourth.txt")
        self.assertEqual(len({item.json()["task_id"] for item in [*batches, await self.client.post(pending)]}), 1)
        self.assertTrue(await task_execution.work_once())
        self.assertTrue(await task_execution.work_once())
        self.assertEqual((await self.client.post(pending)).json()["file_ids"], [fourth["file_id"]])
        indexed = (await self.client.post(TASKS + "/pending/index")).json()
        self.assertCountEqual(indexed["file_ids"], [*ids, third["file_id"]])

    async def test_edit_race_and_reparse_check_revision_and_status(self):
        file = await self.upload()
        path = FILES + "/" + file["file_id"]
        await task_execution.work_once()
        self.assertEqual((await self.client.get(path + "/markdown")).json()["revision"], 1)
        async with self.sessions() as db:
            self.assertIsNone(await db.scalar(select(KnowledgeChunk)))
            saved = await db.get(KnowledgeFile, file["file_id"])
            self.assertEqual(saved.status, "parsed")
            self.assertTrue(saved.markdown_object_name.endswith(".md"))
            self.assertEqual((await db.get(KnowledgeTask, file["task_id"])).results, [
                {"file_id": file["file_id"], "revision": 1, "success": True},
            ])
        edits = await asyncio.gather(
            *[
                self.client.put(path + "/markdown", json={"expected_revision": 1, "markdown": body})
                for body in ("first edit", "second edit")
            ]
        )
        self.assertCountEqual([e.status_code for e in edits], [200, 409])
        self.assertEqual(
            (await self.client.post(path + "/reparse", json={"expected_revision": 1})).status_code, 409
        )
        request = await self.client.post(path + "/reparse", json={"expected_revision": 2})
        self.assertEqual(request.status_code, 202, request.text)
        self.assertEqual((await self.client.post(path + "/index")).status_code, 409)
        blocked = await self.client.put(path + "/markdown", json={"expected_revision": 2, "markdown": "blocked"})
        self.assertEqual(blocked.status_code, 409)
        await task_execution.work_once()
        self.assertEqual((await self.client.get(path + "/markdown")).json()["revision"], 3)

    async def test_crash_between_last_file_commit_and_batch_finish(self):
        file = await self.upload()
        async with self.sessions() as db:
            task = await claim_next(db)
            task.attempts = MAX_ATTEMPTS
            await db.commit()
            await knowledge.parse_file(
                db,
                uid="owner",
                kb_id="kb",
                file_id=file["file_id"],
                lease=TaskLease(task.task_id, task.lease_token),
            )
            task.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()
        await task_execution.work_once()
        result = (await self.client.get("/tasks/" + file["task_id"])).json()
        self.assertEqual((result["status"], result["completed"], result["failed"]), ("completed", 1, 0))
        async with self.sessions() as db:
            saved = await db.get(KnowledgeFile, file["file_id"])
            self.assertEqual(saved.markdown_revision, 1)
            self.assertEqual((await self.storage.adownload_file(self.bucket, saved.markdown_object_name)).strip(), b"hello")

    async def test_index_takeover_fences_late_vectors_and_deleted_hits(self):
        # 正文取自当前 PG 分块，不能直接使用向量候选返回的文本。
        file = await self.upload(content=b"current")
        path = FILES + "/" + file["file_id"]
        await task_execution.work_once()
        response = await self.client.post(path + "/index")
        self.assertEqual(response.status_code, 202, response.text)
        async with self.sessions() as db:
            first = await claim_next(db)
        waiting, released = asyncio.Event(), asyncio.Event()
        written = []

        async def upsert(**kwargs):
            record = kwargs["records"][0]
            written.append(record)
            if len(written) == 1:
                waiting.set()
                await released.wait()

        store = SimpleNamespace(
            ensure_chunk_collection=AsyncMock(),
            build_file_index=AsyncMock(side_effect=upsert),
            search=AsyncMock(),
        )
        embedding = SimpleNamespace(
            dimension=2,
            embed_texts=AsyncMock(return_value=[[1.0, 0.0]]),
            embed_query=AsyncMock(return_value=[1.0, 0.0]),
        )
        self.enterContext(
            patch.object(
                knowledge, "_create_embedding_service", AsyncMock(return_value=(embedding, "test:embed", 4))
            )
        )
        self.enterContext(patch.object(knowledge, "_get_knowledge", return_value=store))
        self.addCleanup(setattr, knowledge.sys_config, "rerank_model", knowledge.sys_config.rerank_model)
        knowledge.sys_config.rerank_model = ""
        stale = asyncio.create_task(task_execution.process_task(first))
        try:
            await asyncio.wait_for(waiting.wait(), 10)
            async with self.sessions.begin() as db:
                row = await db.get(KnowledgeTask, first.task_id)
                row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            self.assertTrue(await task_execution.work_once())
            # 模拟清理进程先于外部写入完成。旧写入返回后仍要能再次清理。
            store.delete = AsyncMock()
            with patch.object(cleanup.KnowledgeFactory, "create", return_value=store):
                async with self.sessions() as db:
                    self.assertTrue(await cleanup.cleanup_once(db))
                    self.assertFalse(await cleanup.cleanup_once(db))
            self.assertIn(written[0].id.split(":")[0], store.delete.await_args.kwargs["filter"])
        finally:
            released.set()
        with self.assertRaises(LeaseLost):
            await stale
        self.assertEqual(len(written), 2)
        self.assertNotEqual(written[0].id, written[1].id)
        async with self.sessions() as db:
            published = await db.get(KnowledgeFile, file["file_id"])
            self.assertEqual(written[1].id, published.index_generation + ":0")
            self.assertIsNone(published.processing_task_id)
            self.assertEqual(len((await db.get(KnowledgeTask, first.task_id)).results), 1)
            cleanup_row = (await db.scalars(select(KnowledgeCleanup))).one()
            self.assertIn(written[0].id.split(":")[0], cleanup_row.payload["filter"])
        candidates = [
            {
                "id": record.id,
                "distance": 0.95,
                "entity": {
                    "chunk": content,
                    "metadata": record.metadata,
                    "file_id": file["file_id"],
                    "chunk_id": record.metadata["chunk_id"],
                    "chunk_index": 0,
                },
            }
            for record, content in zip(written, ("stale", "untrusted vector text"), strict=True)
        ]

        store.search.side_effect = lambda **kwargs: candidates[: kwargs["limit"]]

        async def search():
            result = await self.client.post(BASE + "/search", json={"query": "hello", "limit": 1})
            self.assertEqual(result.status_code, 200, result.text)
            return result.json()["hits"]

        self.assertEqual([hit["content"] for hit in await search()], ["current"])
        self.assertEqual((await self.client.delete(path)).status_code, 200)
        self.assertEqual(await search(), [])

    async def test_delete_during_parse_cleans_up_unpublished_objects(self):
        data = await self.upload()
        path = FILES + "/" + data["file_id"]

        async with self.pause_at_stage("saving"):
            self.assertEqual((await self.client.delete(path)).status_code, 200)
            self.assertEqual((await self.client.get(FILES)).json(), [])
        self.assertEqual((await self.client.get("/tasks/" + data["task_id"])).json()["failed"], 1)
        async with self.sessions.begin() as db:
            rows = (await db.scalars(select(KnowledgeCleanup))).all()
            self.assertIn("graph", [row.kind for row in rows])
            # 逐项隔离失败，观察退避期内其他任务仍能回收原件。
            for row in rows:
                if row.kind == "graph":
                    row.available_at = datetime.now(UTC) + timedelta(hours=1)
                if row.kind == "prefix":
                    row.available_at = datetime.now(UTC) - timedelta(hours=1)
        async with self.sessions() as db:
            with self.missing_bucket():
                self.assertTrue(await cleanup.cleanup_once(db))
            retry = await db.scalar(select(KnowledgeCleanup).where(KnowledgeCleanup.kind == "prefix"))
            self.assertEqual(retry.attempts, 1)
            self.assertTrue(retry.last_error)
            while await cleanup.cleanup_once(db):
                pass
            self.assertCountEqual((await db.scalars(select(KnowledgeCleanup.kind))).all(), ["prefix", "graph"])
            retry.available_at = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()
            self.assertTrue(await cleanup.cleanup_once(db))
            self.assertEqual((await db.scalars(select(KnowledgeCleanup.kind))).all(), ["graph"])
        self.assertEqual(list(self.storage.get_client().list_objects(self.bucket)), [], "已删除的文档不能遗留原件或解析结果")

    async def test_delete_base_revokes_running_task_and_preserves_external_cleanup(self):
        file = await self.upload()

        second = await self.upload(auto_parse=False, name="guide.txt", content=b"content")
        async with self.sessions.begin() as db:
            files = await knowledge.list_files(db, uid="owner", kb_id="kb")
            self.assertCountEqual([item.file_id for item in files], [file["file_id"], second["file_id"]])
            with self.assertRaisesRegex(LookupError, "知识库不存在"):
                await knowledge.list_files(db, uid="owner", kb_id="missing")
            guide = await db.get(KnowledgeFile, second["file_id"])
            self.assertEqual((guide.status, guide.markdown_object_name), ("uploaded", None))
            self.assertTrue(guide.original_object_name.endswith("/original/guide.txt"))
            self.assertEqual(await self.storage.adownload_file(self.bucket, guide.original_object_name), b"content")
            db.add(KnowledgeEmbeddingBinding(
                uid="owner", kb_id="kb", collection_name="kb_collection", embedding_model_spec="test:embed",
                embedding_dimension=2, embedding_batch_size=8,
            ))
        async with self.pause_at_stage("downloading"):
            response = await self.client.delete(BASE)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["deleted_file_count"], 2)
        self.assertEqual((await self.client.get("/tasks/" + file["task_id"])).status_code, 404)
        self.assertEqual((await self.client.get(BASE)).status_code, 404)
        async with self.sessions() as db:
            self.assertIsNone(await db.get(KnowledgeFile, file["file_id"]))
            pending = (await db.scalars(select(KnowledgeCleanup))).all()
            self.assertCountEqual([row.kind for row in pending], ["object", "graph", "prefix", "collection", "collection"])
            self.assertCountEqual([row.payload["collection_name"] for row in pending if row.kind == "collection"],
                                  ["kb_collection", knowledge._entity_collection_name("owner", "kb")])
            self.assertIn({"prefix": "knowledge-files/owner/kb/"}, [row.payload for row in pending])
            self.assertIn({"kb_id": "kb"}, [row.payload for row in pending])

    async def test_agent_rechecks_parent_selection_owner_and_disabled_user(self):
        async with self.sessions.begin() as db:
            parent = await db.scalar(select(AgentSession))
            parent.agent_session_metadata = {"knowledge_base_ids": ["kb", "foreign"]}
            child = AgentSession(thread_id="child", uid="owner", agent_id="search", title="Child")
            db.add_all([child, User(uid="other", email="other@test", password_hash="test")])
            await db.flush()
            db.add(KnowledgeBase(kb_id="foreign", uid="other", name="Knowledge"))
            db.add(
                AgentRun(
                    id="lead",
                    thread_id="thread",
                    uid="owner",
                    agent_session_id=parent.id,
                    agent_id="leader",
                    agent_status="running",
                )
            )
            db.add(
                AgentRun(
                    id="run",
                    thread_id="child",
                    uid="owner",
                    agent_session_id=child.id,
                    agent_id="search",
                    run_type="subagent",
                    created_by_run_id="lead",
                    agent_status="running",
                )
            )
            await db.flush()
            db.add(
                AgentSessionRelation(
                    uid="owner",
                    parent_agent_session_id=parent.id,
                    child_agent_session_id=child.id,
                    created_by_run_id="lead",
                )
            )
        runtime = Runtime(context=BaseContext(uid="owner", thread_id="child", run_id="run"))
        async with self.sessions.begin() as db:
            (await db.get(KnowledgeBase, "kb")).settings = {"file_name": "absent"}
            db.add(KnowledgeEmbeddingBinding(
                uid="owner", kb_id="kb", collection_name="only_selected", embedding_model_spec="test:embed",
                embedding_dimension=2, embedding_batch_size=8,
            ))

        async def call(kb_id=None):
            return await tools.knowledge_search.coroutine(query="hello", runtime=runtime, kb_id=kb_id)

        selected = await call()
        self.assertEqual((selected["kb_id"], selected["hits"]), ("kb", []))
        self.assertEqual((selected["embedding_model_spec"], selected["embedding_dimension"]), ("test:embed", 2))
        self.assertIn("error", await call("foreign"))
        async with self.sessions.begin() as db:
            (await db.get(AgentSession, parent.id)).agent_session_metadata = {"knowledge_base_ids": []}
        self.assertIn("error", await call("kb"))
        async with self.sessions.begin() as db:
            (await db.get(AgentSession, parent.id)).agent_session_metadata = {"knowledge_base_ids": ["kb"]}
            (await db.scalar(select(User).where(User.uid == "owner"))).is_active = False
        self.assertIn("error", await call("kb"))

    async def test_resuming_a_session_does_not_grant_access_through_a_revoked_relation(self):
        async with self.sessions.begin() as db:
            owner = await db.scalar(select(AgentSession))
            owner.agent_session_metadata = {"knowledge_base_ids": ["kb"]}
            branch = AgentSession(
                thread_id="branch", uid="owner", agent_id="search", title="Branch",
                agent_session_metadata={"knowledge_base_ids": ["kb"]},
            )
            db.add(branch)
            await db.flush()
            db.add_all([
                AgentRun(
                    id=run_id, uid="owner", thread_id=session.thread_id, agent_session_id=session.id,
                    agent_id=session.agent_id, agent_status="running", run_type="resume", created_by_run_id=source,
                )
                for session, run_id, source in [(owner, "root-resume", "prior"), (branch, "branch-resume", "previous")]
            ])
            await db.flush()
            relation = AgentSessionRelation(
                uid="owner", parent_agent_session_id=owner.id, child_agent_session_id=branch.id,
                created_by_run_id="root-resume",
            )
            db.add(relation)
            await db.flush()
            repo = KnowledgeBaseRepository(db)
            self.assertEqual(await repo.selected_for_run(uid="owner", thread_id="thread", run_id="root-resume"),
                             {"kb": "Knowledge"})
            self.assertEqual(await repo.selected_for_run(uid="owner", thread_id="branch", run_id="branch-resume"),
                             {"kb": "Knowledge"})
            relation.deleted_at = datetime.now(UTC)
            await db.flush()
            self.assertEqual(await repo.selected_for_run(uid="owner", thread_id="branch", run_id="branch-resume"), {})

    async def test_migration_backfills_legacy_markdown_and_refuses_to_rename_duplicates(self):
        first = await self.upload()
        await task_execution.work_once()
        second = await self.upload(False, "other.txt")
        migration = importlib.import_module("migrate.versions.0040_knowledge_publication")

        def apply(conn, step):
            with Operations.context(MigrationContext.configure(conn)):
                step()

        async with self.engine.begin() as conn:
            await conn.run_sync(apply, migration.downgrade)
            await conn.execute(text("UPDATE knowledge_file SET original_file_name = 'demo.txt'"))
        with self.assertRaisesRegex(RuntimeError, "knowledge_file"):
            async with self.engine.begin() as conn:
                await conn.run_sync(apply, migration.upgrade)
        async with self.engine.begin() as conn:
            await conn.execute(
                text("UPDATE knowledge_file SET original_file_name = 'other.txt' WHERE file_id=:id"),
                {"id": second["file_id"]},
            )
            await conn.run_sync(apply, migration.upgrade)
            await conn.run_sync(apply, migration.upgrade)
        async with self.sessions() as db:
            self.assertEqual((await db.get(KnowledgeFile, first["file_id"])).markdown_revision, 1)
            self.assertEqual((await db.get(KnowledgeFile, second["file_id"])).markdown_revision, 0)
