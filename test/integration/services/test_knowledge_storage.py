"""可选的本机存储验证。每次只写随机测试命名空间，结束时回收本次资源。"""

import os
import unittest
from urllib.parse import urlsplit
from uuid import uuid4

from backend.configs import config
from backend.infrastructure.storage.minio import MinioStorage
from backend.services.knowledge_service.base import KnowledgeRecord
from backend.services.knowledge_service.store.milvus.milvus import MilvusKnowledge
from backend.services.knowledge_service.store.neo4j.neo4j_store import Neo4jGraphStore


@unittest.skipUnless(os.getenv("RUN_KNOWLEDGE_STORAGE_TEST") == "1", "显式启用本机存储测试")
class LocalKnowledgeStorageTests(unittest.IsolatedAsyncioTestCase):
    def local(self, url):
        self.assertIn(urlsplit(url).hostname, {"127.0.0.1", "localhost", "::1"})
        return "kb_verify_" + uuid4().hex

    async def test_vectors_text_hybrid_and_cleanup(self):
        name = self.local(config.milvus.uri)
        store = MilvusKnowledge()
        client = store.milvus_client
        self.addAsyncCleanup(client.close)
        self.assertFalse(await client.has_collection(collection_name=name))
        self.addAsyncCleanup(store.drop_collection, collection_name=name)
        data = KnowledgeRecord(id="gen:0", content="知识库 文档 采购", vector=[1.0, 0.0, 0.0, 0.0], metadata={"chunk_index": 0, "chunk_id": "f:0"})
        await store.build_file_index(collection_name=name, file_id="f", dimension=4, records=[data])
        await client.flush(collection_name=name)
        self.assertEqual(await store.capabilities(name), {"bm25": True, "text_match": True})
        for mode in ("vector", "keyword", "hybrid"):
            result = await store.search(collection_name=name, vector=data.vector, query="采购", expression='TEXT_MATCH(chunk, "采购")', mode=mode, limit=1)
            self.assertEqual(result[0]["entity"]["chunk_id"], "f:0")
        hits = [{"source": {"generation": "gen"}, "entity": {"chunk_index": 0}}]
        self.assertEqual(await store.matching_chunks(name, 'TEXT_MATCH(chunk, "采购")', hits), {"f:0"})
        await store.delete(collection_name=name, filter='id like "gen:%"')
        self.assertEqual(await client.query(collection_name=name, filter='file_id == "f"', consistency_level="Strong"), [])

    async def test_neo4j_generation(self):
        name = self.local(config.neo4j.uri)
        graph = Neo4jGraphStore()
        self.addAsyncCleanup(graph._get_driver().close)
        self.assertEqual((await graph.get_graph(kb_id=name))["nodes"], [])
        self.addAsyncCleanup(graph.delete_by_kb, kb_id=name)
        source = {"generation": "new", "revision": 2, "chunk_index": 0, "start_line": 1, "end_line": 2}
        nodes = [{"entity_id": key, "name": key, "type": "test", "description": "test", "source": source} for key in (name + "A", name + "B")]
        await graph.upsert_entities(kb_id=name, file_id="f", entities=nodes)
        await graph.create_relations(kb_id=name, file_id="f", relations=[{"relation_id": "r", "source_entity_id": name + "A", "target_entity_id": name + "B", "source": source, "type": "test"}])
        await graph.delete_by_file(kb_id=name, file_id="f", generation="old")
        self.assertEqual((await graph.get_graph(kb_id=name))["edges"][0]["source"], source)
        await graph.delete_by_file(kb_id=name, file_id="f", generation="new")
        self.assertEqual(await graph.get_graph(kb_id=name), {"nodes": [], "edges": []})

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
