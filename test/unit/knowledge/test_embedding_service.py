"""知识库向量化的分块对应关系、维度和数值约束。"""

import asyncio
from unittest.mock import AsyncMock, call

import pytest
from langchain_core.embeddings import Embeddings

from backend.services.knowledge_service.embedding import EmbeddingService
from backend.services.knowledge_service.flow.types import DocumentChunk


def test_empty_chunks_are_removed_without_shifting_duplicate_texts_across_batches():
    model = AsyncMock(spec=Embeddings)
    model.aembed_documents.side_effect = [[[1, 0], [0, 1]], [[2, 3]]]
    service = EmbeddingService(model, model_spec="local:embed", batch_size=2)
    first = DocumentChunk("  同名 ", metadata={"page": 1})
    second = DocumentChunk("中间段")
    last = DocumentChunk("同名", metadata={"page": 3})

    result = asyncio.run(service.embed_chunks([first, DocumentChunk(" \n"), second, last]))

    assert model.aembed_documents.await_args_list == [call(["同名", "中间段"]), call(["同名"])]
    assert [(item.chunk, item.embedding) for item in result] == [(first, [1, 0]), (second, [0, 1]), (last, [2, 3])]
    assert service.dimension == 2


@pytest.mark.parametrize(
    ("vectors", "error"),
    [
        ([], "数量"),
        ([[]], "空向量"),
        ([[1.0]], "维度"),
        ([[1.0, float("nan")]], "非有限"),
        ([[float("inf"), 0.0]], "非有限"),
    ],
)
def test_invalid_provider_vectors_are_rejected_before_binding(vectors, error):
    model = AsyncMock(spec=Embeddings)
    model.aembed_documents.return_value = vectors
    service = EmbeddingService(model, model_spec="local:embed", batch_size=2, expected_dimension=2)

    with pytest.raises(ValueError, match=error):
        asyncio.run(service.embed_texts(["内容"]))


def test_a_query_cannot_change_the_dimension_observed_during_ingestion():
    model = AsyncMock(spec=Embeddings)
    model.aembed_documents.return_value = [[1, 2]]
    model.aembed_query.return_value = [3]
    service = EmbeddingService(model, model_spec="local:embed", batch_size=2)

    asyncio.run(service.embed_texts(["入库文本"]))
    with pytest.raises(ValueError, match="维度"):
        asyncio.run(service.embed_query("检索词"))
    assert service.dimension == 2
