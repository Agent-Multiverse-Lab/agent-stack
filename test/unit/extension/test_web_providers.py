"""不经过数据库或网络，验证搜索工具的供应商协议。"""

import asyncio
import json
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from backend.services.extension_service.web import providers
from backend.services.extension_service.web.providers import FetchInput, ProviderError, SearchInput, execute
from backend.services.extension_service.web.settings import WebError


@pytest.fixture
def gateway(monkeypatch):
    """保留真实的请求编码和响应处理，只替换传输层。"""
    handler = Mock()
    client = httpx.AsyncClient
    monkeypatch.setattr(providers.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs))
    return handler


@pytest.mark.parametrize(
    ("provider", "request_body", "reason"),
    [
        ("tavily", SearchInput(query="新闻", count=21), "20 条"),
        ("deepseek", SearchInput(query="a" * 120, sites=["example.org"]), "128 个字符"),
        ("deepseek", SearchInput(query="新闻", include_raw_content=True, content_format="text"), "Markdown"),
        ("doubao", SearchInput(query="字" * 101), "100 个字符"),
        ("doubao", FetchInput(url="https://example.org/report"), "不支持网页抓取"),
    ],
)
def test_provider_constraints_fail_before_sending_a_request(gateway, provider, request_body, reason):
    with pytest.raises(WebError, match=reason):
        asyncio.run(execute(request_body, provider, SecretStr("test-only")))
    gateway.assert_not_called()


@pytest.mark.parametrize("period", ["2026-02-29..2026-03-01", "2026-06-02..2026-06-01", "2026-10-01.."])
def test_search_rejects_invalid_or_reversed_calendar_ranges(period):
    with pytest.raises(ValidationError) as error:
        SearchInput(query="天气", time_range=period)
    assert error.value.errors()[0]["loc"] == ("time_range",)


def test_tavily_preserves_date_endpoints_and_truncates_before_projecting_results(gateway):
    item = {"url": "https://example.org", "title": "观测", "content": "摘要", "raw_content": "正文", "score": 0}
    gateway.return_value = httpx.Response(200, json={"results": [item, {"title": "多余的结果"}]})
    search = SearchInput(query="  天气  ", time_range="2024-02-29..2024-03-01", count=1, include_raw_content=True, content_format="text")

    result = asyncio.run(execute(search, "tavily", SecretStr("test-only")))

    sent = json.loads(gateway.call_args.args[0].content)
    assert (sent["start_date"], sent["end_date"]) == ("2024-02-29", "2024-03-01")
    assert sent["include_raw_content"] == "text"
    assert result["query"] == "天气"
    [row] = result["results"]
    assert (row["relevant_content"], row["raw_content"], row["score"]) == ("摘要", "正文", 0)


@pytest.mark.parametrize(("provider", "reply"), [("tavily", {"results": [{"raw_content": "  "}]}), ("deepseek", {"content": None})])
def test_fetch_requires_nonblank_content_even_after_http_success(gateway, provider, reply):
    gateway.return_value = httpx.Response(200, json=reply)
    with pytest.raises(ProviderError, match="未返回网页正文"):
        asyncio.run(execute(FetchInput(url="https://example.org/report"), provider, SecretStr("test-only")))
