"""知识库存储集成测试。每次只写随机测试命名空间，结束时回收本次资源。"""

import asyncio
import json
import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_openai import ChatOpenAI
from minio import Minio
from minio.credentials import AssumeRoleProvider
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.configs import config
from backend.infrastructure.database.models import KnowledgeBase, KnowledgeEmbeddingBinding, KnowledgeFile, ModelProvider, User
from backend.infrastructure.storage.minio import MinioStorage
from backend.services.knowledge_service import operations, tasks
from backend.services.knowledge_service.base import KnowledgeRecord
from backend.services.knowledge_service.chunking.dispatcher import chunk_markdown
from backend.services.knowledge_service.embedding import EmbeddingService
from backend.services.knowledge_service.factory import KnowledgeFactory
from backend.services.knowledge_service.flow import Pipeline, RaptorPostProcessor
from backend.services.knowledge_service.graph import GraphEntity, GraphExtractionResult, GraphExtractor, GraphRelation
from backend.services.knowledge_service.repositories.task_repository import TaskLease, claim_next
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions
from backend.services.knowledge_service.store.neo4j.neo4j_store import get_graph_store
from backend.services.model_service.model_provider.embedding import HttpEmbeddings
from test.support.object_storage import LocalSTSClient, isolated_minio, knowledge_bucket
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter


@pytest.mark.skipif(
    os.getenv("RUN_DOCKER_SANDBOX_TEST") != "1" and not os.getenv("SANDBOX_TEST_MINIO_PORT"),
    reason="需要隔离的 MinIO",
)
def test_prefix_delete_reports_partial_failure():
    with isolated_minio() as admin, knowledge_bucket(admin) as bucket:
        for key in ("stage/a", "stage/b", "staged/c"):
            admin.upload_file(bucket, key, b"data")
        # 临时凭据可以列举整个桶，但只能删除第一个对象。
        arn = f"arn:aws:s3:::{bucket}"
        policy = {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": ["s3:ListBucket", "s3:GetBucketLocation", "s3:DeleteObject"],
            "Resource": [arn, f"{arn}/stage/a"],
        }]}
        credentials = AssumeRoleProvider(
            sts_endpoint=f"http://{admin.minio_endpoint}", access_key=admin.minio_access_key,
            secret_key=admin.minio_secret_key, policy=json.dumps(policy), http_client=LocalSTSClient(),
        )
        limited = MinioStorage()
        limited._client = Minio(admin.minio_endpoint, secure=False, credentials=credentials)
        with pytest.raises(RuntimeError, match="stage/ 下有 1 个对象删除失败"):
            limited.delete_objects_by_prefix(bucket, "stage/")
        remaining = {obj.object_name for obj in admin.get_client().list_objects(bucket, recursive=True)}
        assert remaining == {"stage/b", "staged/c"}
        assert admin.delete_objects_by_prefix(bucket, "stage/") == 1
        assert admin.download_file(bucket, "staged/c") == b"data"


@unittest.skipUnless(os.getenv("RUN_KNOWLEDGE_STORAGE_TEST") == "1", "显式启用本机存储测试")
class LocalKnowledgeStorageTests(unittest.IsolatedAsyncioTestCase):
    chunk_dimension = 768

    def assert_local(self, url):
        self.assertIn(urlsplit(url).hostname, {"127.0.0.1", "localhost", "::1"})

    def local(self, url):
        self.assert_local(url)
        return "kb_verify_" + uuid4().hex

    def catalog(self, name, **settings):
        """在独立 SQLite 中登记发布版本，默认没有可用的模型。"""
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_test_tables(conn)
        session = self.enterContext(Session(engine))
        session.add(User(uid="owner", email="user@test.local", password_hash="unused"))
        session.add(KnowledgeBase(
            kb_id=name, uid="owner", name="Docs", settings={"min_score": 1.0, "rerank": False, **settings},
        ))
        session.add(KnowledgeEmbeddingBinding(
            uid="owner", kb_id=name, collection_name=name, embedding_model_spec="unconfigured:embed",
            embedding_dimension=self.chunk_dimension, embedding_batch_size=4,
        ))
        for key in ("f", "other"):
            session.add(KnowledgeFile(
                kb_id=name, file_id=key, original_file_name=key + ".md", original_object_name=key,
                content_type="text/markdown", file_size=10, status="extracted",
                index_generation="gen" if key == "f" else "other", markdown_revision=2,
            ))
        session.commit()
        return AsyncSessionAdapter(session)

    async def collection(self, store=None, *, entity_kb=None):
        name = self.local(config.milvus.uri)
        if entity_kb is not None:
            name = operations._entity_collection_name("owner", entity_kb)
        if store is None:
            store = KnowledgeFactory.create("milvus")
            self.addCleanup(KnowledgeFactory.clear_cache, "milvus")
            self.addAsyncCleanup(store.milvus_client.close)
        self.assertFalse(await store.milvus_client.has_collection(collection_name=name))
        self.addAsyncCleanup(store.drop_collection, collection_name=name)
        return name, store

    async def publish_fixture(self, client, name, expected):
        # flush 只保证落盘。先用强一致读验收写入，再等测试所用的默认读视图看见整批数据。
        await client.flush(collection_name=name)
        options = {"collection_name": name, "filter": "", "output_fields": ["count(*)"]}
        strong, = await client.query(**options, consistency_level="Strong", timeout=15)
        self.assertEqual(strong["count(*)"], expected)
        async with asyncio.timeout(15):
            while True:
                visible, = await client.query(**options, timeout=5)
                if visible["count(*)"] == expected:
                    return
                await asyncio.sleep(0.1)

    async def index_chunk(self, store, name, file_id, generation, content, *, lines=(1, 1)):
        record = KnowledgeRecord(
            id=f"{generation}:0", content=content, vector=[1.0] * self.chunk_dimension,
            metadata={"chunk_index": 0, "chunk_id": f"{file_id}:0", "start_line": lines[0], "end_line": lines[1]},
        )
        await store.build_file_index(collection_name=name, file_id=file_id, dimension=self.chunk_dimension, records=[record])

    async def test_vectors_text_hybrid_and_cleanup(self):
        name, store = await self.collection()
        client = store.milvus_client
        vector = [1.0] * self.chunk_dimension
        for generation, file_id in (("old", "f"), ("gen", "f"), ("other", "other")):
            await self.index_chunk(store, name, file_id, generation, "知识库 文档 采购", lines=(18, 19))
        await self.publish_fixture(client, name, 3)
        self.assertEqual(await store.capabilities(name), {"bm25": True, "text_match": True})

        # 同一客户端的实体集合独立绑定维度，不能沿用分块向量的维度。
        entities, _ = await self.collection(store)
        entity_vector = [1.0] * 512
        await store.upsert_entities(collection_name=entities, dimension=len(entity_vector), rows=[{
            "id": "e", "name": "采购", "entity_type": "topic", "description": "采购主题",
            "file_id": "f", "entity_embeding": entity_vector,
        }])
        await self.publish_fixture(client, entities, 1)
        [entity] = await store.search_entities(collection_name=entities, vector=entity_vector, limit=1)
        self.assertEqual(entity["id"], "e")

        # 范围外文件的文本和向量完全相同，任一路漏掉过滤条件都会带回它。
        expression = 'file_id in ["f"] and TEXT_MATCH(chunk, "采购")'
        for mode in ("vector", "keyword", "hybrid"):
            with self.subTest(mode=mode):
                result = await store.search(
                    collection_name=name, vector=vector, query="采购", mode=mode, limit=8,
                    expression=expression,
                )
                self.assertCountEqual([row["id"] for row in result], ["gen:0", "old:0"])

        db = self.catalog(name)
        all_files = await operations.search(
            db, uid="owner", kb_id=name, query="采购", options=KnowledgeSearchOptions(search_mode="keyword"),
        )
        self.assertCountEqual([row["id"] for row in all_files["hits"]], ["f:0", "other:0"])
        self.assertEqual(await store.matching_chunks(name, expression, all_files["hits"]), {"f:0"})

        options = KnowledgeSearchOptions(search_mode="keyword", file_ids=["f"])
        response = await operations.search_chunks(db, uid="owner", kb_id=name, query="采购", options=options)
        [hit] = response["hits"]
        self.assertEqual((hit["file_id"], hit["score_type"]), ("f", "bm25"))
        self.assertLess(hit["score"], 1.0)
        self.assertEqual(hit["source"], {"generation": "gen", "revision": 2, "start_line": 18, "end_line": 19})
        self.assertNotIn("search_mode", (await db.get(KnowledgeBase, name)).settings)

        await store.delete(collection_name=name, filter='id like "gen:%"')
        remaining = await client.query(
            collection_name=name, filter='file_id == "f"', output_fields=["id"], consistency_level="Strong",
        )
        self.assertEqual([row["id"] for row in remaining], ["old:0"])

    async def test_legacy_index_refuses_unsupported_filters_before_embedding(self):
        name, store = await self.collection()
        await store.milvus_client.create_collection(collection_name=name, dimension=self.chunk_dimension)
        db = self.catalog(name)
        for options, reason in (({"search_mode": "hybrid"}, "BM25"), ({"exact_phrase": "保修条款"}, "文本匹配")):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, reason):
                await operations.search_chunks(
                    db, uid="owner", kb_id=name, query="采购", options=KnowledgeSearchOptions(**options),
                )

    async def register_model(self, db, category, url, model_id):
        self.assert_local(url)
        db.add(ModelProvider(
            provider_id="local", name="Local", protocol="openai_compatible", base_url=url, is_enabled=True,
            api_key="local-only", enabled_models=[{"model_id": model_id, "category": category}],
        ))
        await db.flush()
        return f"local:{model_id}"

    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_CHAT_URL"), "需要本机聊天模型")
    async def test_chat_generates_answer_with_citations(self):
        name, store = await self.collection()
        db = self.catalog(name, search_mode="keyword")
        model_ref = await self.register_model(
            db, "chat", os.environ["KNOWLEDGE_TEST_CHAT_URL"], os.getenv("KNOWLEDGE_TEST_CHAT_MODEL", "qwen2.5:0.5b"),
        )
        documents = {
            "f": "采购合同的质保期为两年。" + "签收后请妥善保管发票与保修单。" * 24,
            "other": "采购合同自验收之日起计算质保期。",
        }
        for file_id, content in documents.items():
            file = await db.get(KnowledgeFile, file_id)
            await self.index_chunk(store, name, file_id, file.index_generation, content)
        await self.publish_fixture(store.milvus_client, name, len(documents))
        result = await operations.chat(
            db, uid="owner", kb_id=name, query="采购合同的质保期是多久？", limit=2, model_ref=model_ref,
        )
        self.assertTrue(result["answer"].strip())
        self.assertNotEqual(result["answer"], operations._CHAT_NO_ANSWER)
        self.assertCountEqual(
            [(c["file_id"], c["file_name"], c["chunk_id"], c["excerpt"]) for c in result["citations"]],
            [(key, f"{key}.md", f"{key}:0", text[:300]) for key, text in documents.items()],
        )

    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_CHAT_URL"), "需要本机聊天模型")
    async def test_chat_graph_extraction_and_json_fallback(self):
        url = os.environ["KNOWLEDGE_TEST_CHAT_URL"]
        self.assert_local(url)
        document = "星桥公司是一家软件企业。青云系统是一款办公产品。星桥公司研发了青云系统。\n实体：星桥公司、青云系统。\n关系：星桥公司研发青云系统。"
        formats = []

        async def record_format(request):
            formats.append(json.loads(request.content).get("response_format", {}).get("type"))

        async with httpx.AsyncClient(event_hooks={"request": [record_format]}) as client:
            model = ChatOpenAI(
                model=os.getenv("KNOWLEDGE_TEST_CHAT_MODEL", "qwen2.5:0.5b"), base_url=url,
                api_key="local-only", http_async_client=client, temperature=0, timeout=90, max_retries=0,
            )
            # 普通提示链只支持文本调用，抽取器需回退到 JSON 解析。
            prompt = ChatPromptTemplate.from_messages([
                ("system", "输出一个 JSON 对象，包含 entities 和 relations 两个数组。"),
                MessagesPlaceholder("messages"),
            ])
            text_chain = prompt | model.bind(response_format={"type": "json_object"})
            for mode, provider in (("json_schema", model), ("json_object", text_chain)):
                with self.subTest(mode=mode):
                    formats.clear()
                    result = await GraphExtractor(model=provider).extract(document)
                    self.assertEqual(formats, [mode])
                    self.assertTrue({"星桥公司", "青云系统"}.intersection(entity.name for entity in result.entities))

    def embedding_config(self):
        url = os.environ["KNOWLEDGE_TEST_EMBEDDING_URL"]
        self.assert_local(url)
        return url, os.getenv("KNOWLEDGE_TEST_EMBEDDING_MODEL", "all-minilm:22m")

    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_EMBEDDING_URL"), "需要本机向量模型")
    def test_embedding_semantic_chunks_preserve_source(self):
        url, model_id = self.embedding_config()
        model = HttpEmbeddings(model=model_id, base_url=url, api_key="local-only")
        sentences = [
            "Bread is baked in the oven.", "The yeast makes the dough rise.",
            "Planets orbit distant stars.", "The telescope helps us see the moon.",
        ]
        source = "# General\n\n" + " ".join(sentences)
        config = {"chunk_preset_id": "semantic", "chunk_parser_config": {"chunk_token_num": 2}}
        chunks = chunk_markdown(source, "f", "notes.md", config, embed_fn=model.embed_documents)
        self.assertEqual(len(chunks), len(sentences))
        for row, sentence in zip(chunks, sentences, strict=True):
            self.assertEqual((row["start_line"], row["end_line"]), (3, 3))
            self.assertEqual(source[row["start_char_pos"]:row["end_char_pos"]], sentence)
            self.assertIn(sentence, row["content"])

    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_EMBEDDING_URL"), "需要本机向量模型")
    async def test_embedding_raptor_clusters_document_sections(self):
        url, model_id = self.embedding_config()
        model = HttpEmbeddings(model=model_id, base_url=url, api_key="local-only")
        topics = (
            ("Bakery", "Mix flour and yeast, knead the bread dough and bake in the oven."),
            ("Telescope", "Observe the orbit of distant planets and stars in the galaxy."),
        )
        sections = [f"# {topic} {i}\n\n{body}" for topic, body in topics for i in range(10)]
        pipeline = Pipeline()
        document = await pipeline.parse_document("\n\n".join(sections).encode(), file_name="notes.md")
        chunks = pipeline.chunk_document(document, title_method="group")
        self.assertEqual(len(chunks), len(sections))

        result = await RaptorPostProcessor(model, max_clusters=2).process(chunks)
        self.assertIs(result, chunks)
        labels = [chunk.metadata["raptor_cluster_id"] for chunk in result]
        self.assertEqual(set(labels), {0, 1})
        self.assertTrue(set(labels[:10]).isdisjoint(labels[10:]))
        for chunk, section in zip(result, sections, strict=True):
            self.assertEqual(chunk.metadata["heading_path"], [section.splitlines()[0][2:]])
            self.assertTrue(0 <= chunk.metadata["raptor_cluster_probability"] <= 1)

    @unittest.skipUnless(os.getenv("KNOWLEDGE_TEST_EMBEDDING_URL"), "需要本机向量模型")
    async def test_embedding_search_entities_maps_hits_with_similarity(self):
        kb_id = "kb_verify_" + uuid4().hex
        name, store = await self.collection(entity_kb=kb_id)
        db = self.catalog(kb_id)
        binding = await db.get(KnowledgeEmbeddingBinding, ("owner", kb_id))
        url, model_id = self.embedding_config()
        binding.embedding_model_spec = await self.register_model(db, "embedding", url, model_id)
        binding.embedding_batch_size = 2
        query = "buying office supplies"
        batches = []

        async def record_batch(request):
            batches.append(json.loads(request.content)["input"])

        async with httpx.AsyncClient(event_hooks={"request": [record_batch]}) as client:
            model = HttpEmbeddings(model=model_id, base_url=url, api_key="local-only", client=client)
            service = EmbeddingService(
                model, model_spec=binding.embedding_model_spec, batch_size=binding.embedding_batch_size,
            )
            visible, hidden, query_vector = await service.embed_texts(["procurement", "procurement", query])
        self.assertEqual(batches, [["procurement", "procurement"], [query]])
        self.assertEqual(service.dimension, len(query_vector))
        binding.embedding_dimension = service.dimension
        await db.commit()

        # 两个文件有同名实体，业务库只发布了 f。
        rows = [
            {"id": key, "file_id": file_id, "name": "procurement", "entity_type": "topic",
             "description": "purchasing", "entity_embeding": vector}
            for key, file_id, vector in (("visible", "f", visible), ("hidden", "removed", hidden))
        ]
        await store.upsert_entities(collection_name=name, dimension=service.dimension, rows=rows)
        await self.publish_fixture(store.milvus_client, name, len(rows))
        raw = await store.search_entities(collection_name=name, vector=query_vector, limit=2)
        scores = {row["id"]: row["distance"] for row in raw}
        self.assertEqual(set(scores), {"visible", "hidden"})

        result = await operations.search_entities(db, uid="owner", kb_id=kb_id, query=query, limit=2)
        [hit] = result["hits"]
        self.assertEqual(hit, {
            "entity_id": "visible", "name": "procurement", "type": "topic", "description": "purchasing",
            "file_id": "f", "similarity": pytest.approx(scores["visible"], abs=1e-5),
        })

    async def empty_graph(self, name):
        self.assert_local(config.neo4j.uri)
        graph = get_graph_store()
        if graph._driver is None:
            self.addCleanup(setattr, graph, "_driver", None)
            self.addAsyncCleanup(graph._get_driver().close)
        self.assertEqual((await graph.get_graph(kb_id=name))["nodes"], [])
        self.addAsyncCleanup(graph.delete_by_kb, kb_id=name)
        return graph

    async def test_neo4j_generation(self):
        name = self.local(config.neo4j.uri)
        graph = await self.empty_graph(name)
        source = {"generation": "gen", "revision": 2, "chunk_index": 0, "start_line": 1, "end_line": 2}
        stale = {**source, "generation": "old"}
        nodes = [
            {"entity_id": key, "name": f"节点-{key}", "type": "test", "description": "test", "source": evidence}
            for key, evidence in (("a", source), ("legacy", None), ("stale", stale))
        ]
        await graph.upsert_entities(kb_id=name, file_id="f", entities=nodes)
        await graph.create_relations(kb_id=name, file_id="f", relations=[
            {"relation_id": key, "source_entity_id": "a", "target_entity_id": target, "source": evidence, "type": key}
            for key, target, evidence in (("visible", "legacy", source), ("old", "legacy", stale), ("orphan", "stale", source))
        ])
        # 物理清理前，读取时已剔除旧代次的节点、关系和失去端点的关系。
        self.assertEqual(len((await graph.get_graph(kb_id=name))["edges"]), 3)
        result = await operations.get_graph(self.catalog(name), uid="owner", kb_id=name)
        self.assertEqual((result["entity_count"], result["relation_count"]), (2, 1))
        self.assertEqual({node["entity_id"]: node["name"] for node in result["nodes"]}, {"a": "节点-a", "legacy": "节点-legacy"})
        [edge] = result["edges"]
        self.assertEqual((edge["source_entity_id"], edge["target_entity_id"]), ("a", "legacy"))
        self.assertEqual((edge["relation_id"], edge["source"]), ("visible", source))

        await graph.delete_by_file(kb_id=name, file_id="f", generation="old")
        self.assertEqual((await graph.get_graph(kb_id=name))["edges"], [edge])
        await graph.delete_by_file(kb_id=name, file_id="f", generation="gen")
        self.assertEqual([node["entity_id"] for node in (await graph.get_graph(kb_id=name))["nodes"]], ["legacy"])
        await graph.delete_by_file(kb_id=name, file_id="f")
        self.assertEqual(await graph.get_graph(kb_id=name), {"nodes": [], "edges": []})

    async def claim_extraction(self, db, name):
        file = await db.get(KnowledgeFile, "f")
        file.markdown_object_name = "parsed/f.md"
        await tasks.create_task(db, "owner", name, "extract", {"file_ids": ["f"]})
        task = await claim_next(db)
        return TaskLease(task.task_id, task.lease_token)

    async def test_legacy_chunks_and_failed_extraction_keep_text_searchable(self):
        name, store = await self.collection()
        db = self.catalog(name, search_mode="keyword")
        file = await db.get(KnowledgeFile, "f")
        file.status = "indexed"
        records = [
            KnowledgeRecord(id=f"gen:{i}", content="文" * 1000, vector=[1.0] * self.chunk_dimension)
            for i in range(64)
        ]
        records.append(KnowledgeRecord(
            id="gen:64", content="文末采购条款", vector=[1.0] * self.chunk_dimension,
            metadata={"start_line": 201, "end_line": 202, "chunk_id": "f:64"},
        ))
        await store.build_file_index(collection_name=name, file_id="f", dimension=self.chunk_dimension, records=records)
        await self.publish_fixture(store.milvus_client, name, len(records))
        chunks = [chunk async for chunk in operations._published_chunks(store, name, file)]
        self.assertEqual([text for text, _ in chunks], [row.content for row in records])
        self.assertEqual(chunks[-1][1], {
            "chunk_index": 64, "start_line": 201, "end_line": 202, "generation": "gen", "revision": 2,
        })

        lease = await self.claim_extraction(db, name)
        with self.assertRaisesRegex(LookupError, "模型供应商不存在"):
            await operations.extract_file(db, uid="owner", kb_id=name, file_id="f", lease=lease, model_ref="missing:chat")
        await db.refresh(file)
        self.assertEqual((file.status, file.processing_task_id), ("indexed", None))
        self.assertIn("模型供应商不存在", file.error_message)
        self.assertEqual((await lease.lock(db)).results, [{"file_id": "f", "success": False, "error": file.error_message}])
        result = await operations.search_chunks(db, uid="owner", kb_id=name, query="采购")
        self.assertEqual([hit["chunk_id"] for hit in result["hits"]], ["f:64"])

    async def test_legacy_reextraction_reuses_only_published_entities(self):
        name = "kb_verify_" + uuid4().hex
        collection, store = await self.collection(entity_kb=name)
        neo = await self.empty_graph(name)
        db = self.catalog(name)
        # 三个正交向量分别指向已发布、文件已删除、待替换的旧实体。
        vectors = [[float(i == j) for j in range(self.chunk_dimension)] for i in range(3)]
        rows = []
        for (key, file_id), vector in zip((("shared", "other"), ("orphan", "removed"), ("old", "f")), vectors, strict=True):
            rows.append({"id": key, "file_id": file_id, "name": key, "entity_type": "test",
                         "description": key, "entity_embeding": vector})
            await neo.upsert_entities(kb_id=name, file_id=file_id, entities=[
                {"entity_id": key, "name": key, "type": "test", "description": key, "source": None},
            ])
        await store.upsert_entities(collection_name=collection, dimension=self.chunk_dimension, rows=rows)
        await self.publish_fixture(store.milvus_client, collection, len(rows))

        lease = await self.claim_extraction(db, name)
        _, file = await lease.file(db, "owner", name, "f", "extract", start=True)
        file.status = "extracting"
        await db.commit()
        binding = await db.get(KnowledgeEmbeddingBinding, ("owner", name))
        source = {"generation": "gen", "revision": 2, "chunk_index": 64, "start_line": 201, "end_line": 202}
        graph = operations._ExtractedGraph()
        graph.add(GraphExtractionResult(
            entities=[GraphEntity(name="OpenAI"), GraphEntity(name="GPT")],
            relations=[GraphRelation(source="OpenAI", target="GPT", type="发布")],
        ), source)
        await operations._publish_extracted_graph(
            db, lease=lease, binding=binding, file_id="f", re_extract=True, graph=graph,
            vectors=vectors[:2], entity_store=store, graph_store=neo,
        )
        await db.refresh(file)
        self.assertEqual((file.status, file.processing_task_id, file.error_message), ("extracted", None, None))
        self.assertEqual((await lease.lock(db)).results, [
            {"file_id": "f", "success": True, "entity_count": 2, "relation_count": 1},
        ])
        result = await neo.get_graph(kb_id=name)
        [node] = [node for node in result["nodes"] if node["file_id"] == "f"]
        self.assertEqual((node["name"], node["source"]), ("GPT", source))
        [edge] = result["edges"]
        self.assertEqual((edge["source_entity_id"], edge["target_entity_id"], edge["source"]),
                         ("shared", node["entity_id"], source))
        current = await store.milvus_client.query(
            collection_name=collection, filter='file_id == "f"', output_fields=["id"], consistency_level="Strong",
        )
        self.assertEqual([row["id"] for row in current], [node["entity_id"]])

    async def test_rustfs_object(self):
        bucket = self.local("http://" + config.minio_endpoint).replace("_", "-")
        store = MinioStorage()
        client = store.get_client()
        self.assertFalse(client.bucket_exists(bucket))
        client.make_bucket(bucket)
        self.addCleanup(client.remove_bucket, bucket)
        self.addAsyncCleanup(store.adelete_file, bucket, "stage/source.md")
        await store.aupload_file(bucket, "stage/source.md", b"example", "text/markdown")
        self.assertEqual(await store.adownload_file(bucket, "stage/source.md"), b"example")
