"""覆盖行号、检索过滤、旧库兼容和分数语义。"""

from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import ValidationError

from backend.services.knowledge_service import operations as service
from backend.services.knowledge_service.flow import Pipeline
from backend.services.knowledge_service.flow.index_markdown import index_document
from backend.services.knowledge_service.retrieval import highlights, text_filter, validate_retrieval
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions, KnowledgeSettings
from backend.services.knowledge_service.store.milvus.milvus import MilvusKnowledge


@pytest.mark.parametrize("method", ["hierarchy", "group", "token"])
def test_line_offsets_include_blank_lines_and_distinguish_repeated_phrases(method):
    markdown = "\r\n# A\r\n\r\n条款相同\r\n\r\n# B\r\n\r\n条款相同\r\n"
    document = index_document(markdown.encode())
    chunks = Pipeline().chunk_document(
        document, chunker="token" if method == "token" else "title",
        title_method="group" if method == "group" else "hierarchy", chunk_token_size=3,
    )
    for text, line in (("A", 4), ("B", 8)):
        matches = [chunk for chunk in chunks if chunk.metadata["start_line"] <= line <= chunk.metadata["end_line"]]
        assert matches and any("条" in chunk.text for chunk in matches)
        if method == "hierarchy":
            assert all(text in chunk.text and chunk.metadata["start_line"] == line for chunk in matches)


def test_long_markdown_keeps_one_range_instead_of_a_json_record_for_each_line():
    document = index_document(("a\n" * 2000).encode())
    chunks = Pipeline().chunk_document(document, chunker="token", chunk_token_size=8192)
    assert chunks[0].metadata["start_line"] == 1
    assert chunks[-1].metadata["end_line"] == 2000
    assert all("block_metadata" not in chunk.metadata for chunk in chunks)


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


class RetrievalTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = KnowledgeSettings(min_score=0.9, rerank=False)
        self.store = AsyncMock()
        self.store.capabilities.return_value = {"bm25": True, "text_match": True}
        self.store.search.return_value = [
            {"id": f"{generation}:0", "distance": 0.0, "entity": {
                "chunk": "采购条款", "chunk_index": 0, "file_id": file_id,
                "chunk_id": f"{file_id}:0", "metadata": {"start_line": 18, "end_line": 19},
            }}
            for generation, file_id in [("old", "f1"), ("g2", "f2"), ("g1", "f1")]
        ]
        files = AsyncMock()
        files.published.return_value = {
            fid: SimpleNamespace(file_id=fid, original_file_name=f"{fid}.md", markdown_revision=2, index_generation=gen)
            for fid, gen in (("f1", "g1"), ("f2", "g2"))
        }
        self.enterContext(patch.object(service, "KnowledgeFileRepository", return_value=files))
        self.workspace = self.enterContext(patch.object(service, "KnowledgeWorkspaceRepository", return_value=AsyncMock())).return_value
        self.enterContext(patch.object(service, "_get_knowledge", return_value=self.store))
        self.enterContext(patch.object(service, "_workspace_settings", AsyncMock(return_value=self.settings)))
        binding = SimpleNamespace(kb_id="k", collection_name="kb", embedding_model_spec="test:m", embedding_dimension=3, embedding_batch_size=4)
        self.enterContext(patch.object(service, "_require_binding", AsyncMock(return_value=binding)))
        self.embed = self.enterContext(patch.object(service, "_create_embedding_service", AsyncMock(return_value=(AsyncMock(), "test:m", 4))))

    async def search(self, **options):
        return await service.search_chunks(None, uid="u", kb_id="k", query="采购", options=KnowledgeSearchOptions(**options))

    async def test_graph_filters_stale_entities_and_edges_but_keeps_legacy_sources(self):
        store = AsyncMock()
        published = {"revision": 2, "generation": "g1"}
        stale = {"revision": 2, "generation": "old"}
        store.get_graph.return_value = {
            "nodes": [
                {"file_id": "f1", "entity_id": key, "source": source}
                for key, source in (("a", published), ("b", None), ("c", stale))
            ],
            "edges": [
                {"file_id": "f1", "source_entity_id": "a", "target_entity_id": target, "source": source}
                for target, source in (("b", published), ("b", stale), ("c", published))
            ],
        }
        with (
            patch.object(service, "get_graph_store", return_value=store),
            patch.object(service, "KnowledgeBaseRepository", return_value=AsyncMock()),
        ):
            result = await service.get_graph(None, uid="u", kb_id="k")
        self.assertEqual([node["entity_id"] for node in result["nodes"]], ["a", "b"])
        self.assertEqual(result["edges"], store.get_graph.return_value["edges"][:1])

    async def test_keyword_skips_model_and_cosine_threshold_with_strict_scope(self):
        result = await self.search(search_mode="keyword", file_ids=["f1"])
        self.embed.assert_not_awaited()
        self.workspace.files.assert_awaited_once_with("k", ["f1"])
        self.assertEqual(len(result["hits"]), 1)
        hit = result["hits"][0]
        self.assertEqual((hit["score_type"], hit["score"]), ("bm25", 0.0))
        self.assertEqual(hit["source"], {"generation": "g1", "revision": 2, "start_line": 18, "end_line": 19})
        self.assertEqual(self.settings.search_mode, "vector")
        self.assertEqual((await self.search())["hits"], [])
        self.embed.assert_awaited_once()

    async def test_legacy_index_refuses_unsupported_filters_before_embedding(self):
        self.store.capabilities.return_value = {"bm25": False, "text_match": False}
        for options in ({"search_mode": "hybrid"}, {"exact_phrase": "保修条款"}):
            with self.assertRaises(ValueError):
                await self.search(**options)
        self.embed.assert_not_awaited()
        self.store.search.assert_not_awaited()

    async def test_both_hybrid_requests_have_identical_hard_filters(self):
        with patch.object(MilvusKnowledge, "_connect_initializer"):
            store = MilvusKnowledge()
        store.milvus_client = AsyncMock()
        store.milvus_client.hybrid_search.return_value = [[]]
        expression = 'file_id in ["f1"]'
        await store.search(collection_name="kb", vector=[1., 2.], query="采购", mode="hybrid", limit=8, expression=expression)
        params = store.milvus_client.hybrid_search.await_args.kwargs
        assert [request.expr for request in params["reqs"]] == [expression, expression]
        assert [request.anns_field for request in params["reqs"]] == ["chunk_embeding", "chunk_sparse"]
