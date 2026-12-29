"""知识库绑定的向量维度和数值约束。"""

import pytest

from backend.services.knowledge_service.embedding import EmbeddingService
from backend.services.model_service.model_provider.embedding import HttpEmbeddings


def test_rejects_mismatched_dimensions_and_non_finite_values():
    model = HttpEmbeddings(model="all-minilm:22m", base_url="http://127.0.0.1:11434/v1/embeddings")
    service = EmbeddingService(model, model_spec=f"local:{model.model}", batch_size=2, expected_dimension=2)

    with pytest.raises(ValueError, match="维度"):
        service._validate_vectors([[1.0]], expected_count=1)
    with pytest.raises(ValueError, match="非有限"):
        service._validate_vectors([[1.0, float("nan")]], expected_count=1)
