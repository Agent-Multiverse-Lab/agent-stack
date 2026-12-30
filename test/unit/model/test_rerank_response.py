"""HTTP 重排适配器在供应商边界拒绝不完整或无法对应候选的结果。"""

import asyncio
import json

import httpx
import pytest

from backend.services.model_service import HttpReranker, RerankDocument, RerankError


async def rerank(handler):
    documents = [RerankDocument(id="b", text="乙", original_rank=2), RerankDocument(id="a", text="甲", original_rank=1)]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        model = HttpReranker(model="rank", api_key="test-only", base_url="https://rank.example.org/v1", client=client)
        return await model.arerank("检索", documents, top_n=10)


def test_top_n_is_capped_before_request_and_ties_use_retrieval_rank():
    def provider(request):
        assert json.loads(request.content)["top_n"] == 2
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.7}, {"index": 1, "relevance_score": 0.7}]})

    result = asyncio.run(rerank(provider))

    assert [(hit.document.id, hit.rerank_rank) for hit in result] == [("a", 1), ("b", 2)]


@pytest.mark.parametrize(
    ("second", "error"),
    [
        (None, "数量"),
        ({"index": 0, "relevance_score": 0.4}, "重复文档索引"),
        ({"index": True, "relevance_score": 0.4}, "非法文档索引"),
        ({"index": -1, "relevance_score": 0.4}, "非法文档索引"),
        ({"index": 1, "relevance_score": False}, "非法相关性分数"),
        ({"index": 1}, "非法相关性分数"),
    ],
)
def test_no_partial_ranking_is_returned_for_invalid_provider_output(second, error):
    results = [{"index": 0, "relevance_score": 0.9}]
    if second is not None:
        results.append(second)

    with pytest.raises(RerankError, match=error) as exc:
        asyncio.run(rerank(lambda _: httpx.Response(200, json={"results": results})))
    assert exc.value.code == "invalid_response"


@pytest.mark.parametrize(("failure", "code"), [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "connection_error")])
def test_transport_errors_do_not_include_private_provider_details(failure, code):
    def provider(request):
        raise failure("private gateway details", request=request)

    with pytest.raises(RerankError) as exc:
        asyncio.run(rerank(provider))
    assert exc.value.code == code
    assert exc.value.status_code is None
    assert "private" not in str(exc.value)
