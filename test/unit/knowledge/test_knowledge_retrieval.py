"""检索选项、分数语义、文本过滤与高亮。"""

import pytest
from pydantic import ValidationError

from backend.services.knowledge_service.operations import _chunk_hit
from backend.services.knowledge_service.retrieval import apply_score_policy, highlights, text_filter, validate_retrieval
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions, KnowledgeSettings


def test_weights_unknown_options_and_empty_scopes_fail_closed():
    with pytest.raises(ValueError, match="正权重"):
        validate_retrieval(KnowledgeSettings(search_mode="hybrid", vector_weight=0, bm25_weight=0))
    for invalid in [{"file_ids": []}, {"vector_weight": -1}, {"collection_name": "test"}, {"use_graph_retrieval": True}]:
        with pytest.raises(ValidationError):
            KnowledgeSearchOptions(**invalid)


def test_text_conditions_and_highlighting_do_not_interpret_user_syntax():
    settings = KnowledgeSettings(required_terms='合约 甲"乙', excluded_terms="草案", exact_phrase="24 个月")
    expression = text_filter(settings, ["f"])
    assert 'file_id in ["f"]' in expression
    assert r'TEXT_MATCH(chunk, "甲\"乙")' in expression
    assert 'not TEXT_MATCH(chunk, "草案")' in expression
    assert 'PHRASE_MATCH(chunk, "24 个月", 0)' in expression
    content = "<img>合约约定保修 24 个月"
    parts = highlights(content, "", settings)
    assert "".join(part["text"] for part in parts) == content
    assert [part["text"] for part in parts if part["matched"]] == ["合约", "24 个月"]


def test_only_cosine_scores_use_the_minimum_and_zero_is_a_valid_score():
    for mode, label in (("keyword", "bm25"), ("hybrid", "hybrid")):
        [hit] = apply_score_policy([{"distance": 0.0}], mode, 0.9)
        result = _chunk_hit(hit)
        assert (result["score_type"], result["score"]) == (label, 0.0)

    hits = [{"distance": score} for score in (None, -0.1, 0.0, 0.9)]
    assert _chunk_hit(apply_score_policy(hits, "vector", None)[0])["score"] is None
    assert apply_score_policy(hits, "vector", 0.9) == [{"distance": 0.9, "score_type": "cosine"}]
    assert [hit["distance"] for hit in apply_score_policy(hits, "vector", 0.0)] == [0.0, 0.9]
    assert all("score_type" not in hit for hit in hits)
