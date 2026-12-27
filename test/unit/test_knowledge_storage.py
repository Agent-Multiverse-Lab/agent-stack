"""用实际 SDK 的 schema 和对象序列化边界检查知识库外部存储。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from backend.infrastructure.storage.minio import MinioStorage
from backend.services.knowledge_service.store.milvus.milvus import MilvusKnowledge


def test_prefix_delete_serializes_keys_and_propagates_partial_errors():
    storage = MinioStorage()
    client = Mock()
    client.list_objects.return_value = [
        SimpleNamespace(object_name="dir/a"),
        SimpleNamespace(object_name="dir/b"),
    ]

    def remove(bucket, keys):
        assert [key.name for key in keys] == ["dir/a", "dir/b"]
        return [SimpleNamespace(name="dir/b")]

    client.remove_objects.side_effect = remove
    with patch.object(storage, "get_client", return_value=client), pytest.raises(RuntimeError):
        storage.delete_objects_by_prefix("knowledgebases", "dir/")


async def _collection_schemas():
    with patch.object(MilvusKnowledge, "_connect_initializer"):
        store = MilvusKnowledge()
    store.milvus_client = AsyncMock()
    store.milvus_client.has_collection.return_value = False
    await store.ensure_chunk_collection("kb_test", 768)
    await store.upsert_entities(collection_name="kg_test", dimension=512, rows=[{"id": "test"}])
    return [call.kwargs["schema"] for call in store.milvus_client.create_collection.await_args_list]


def test_milvus_serializes_bound_dimensions_for_both_schemas():
    import asyncio

    schemas = asyncio.run(_collection_schemas())
    dims = [field.params["dim"] for schema in schemas for field in schema.fields if "dim" in field.params]
    assert dims == [768, 512]
