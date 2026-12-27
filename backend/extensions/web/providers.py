"""将搜索和抓取映射到供应商协议。目标网页只作为请求字段传递。"""

import json
from datetime import date, timedelta
from ipaddress import ip_address
from time import perf_counter
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, FiniteFloat, SecretStr, field_validator

from .settings import PROVIDERS, ProviderId, WebError

_PERIODS = {"OneDay": ("day", 1), "OneWeek": ("week", 7), "OneMonth": ("month", 30), "OneYear": ("year", 365)}


class ProviderError(WebError):
    """供应商错误只保留可向管理员和 Agent 说明的原因。"""


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=400, description="用于检索公开网页的关键词")
    count: int = Field(default=5, ge=1, le=50, description="返回条数，Tavily 上限为 20")
    time_range: str | None = Field(None, description="OneDay、OneWeek、OneMonth、OneYear 或 YYYY-MM-DD..YYYY-MM-DD")
    sites: list[str] | None = Field(None, max_length=20, description="限定域名")
    block_hosts: list[str] | None = Field(None, max_length=5, description="排除域名")
    content_format: Literal["markdown", "text"] = "markdown"
    include_raw_content: bool = Field(False, description="同时返回可用的网页正文")

    @field_validator("time_range")
    @classmethod
    def valid_range(cls, value: str | None) -> str | None:
        if value is not None and value not in _PERIODS:
            start, _, end = value.partition("..")
            if date.fromisoformat(start) > date.fromisoformat(end):
                raise ValueError("时间范围无效")
        return value

    @field_validator("sites", "block_hosts")
    @classmethod
    def valid_domains(cls, domains: list[str] | None) -> list[str] | None:
        for domain in domains or []:
            if not domain or any(not (c.isalnum() or c in ".-") for c in domain):
                raise ValueError("站点筛选只接受域名")
        return domains


def _public_url(value: str) -> str:
    if "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("网页地址无效")
    parts = urlsplit(value)
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("网页地址必须有主机且不能包含凭据")
    parsed = AnyHttpUrl(value)
    host = (parsed.host or "").strip("[]").rstrip(".")
    try:
        address = ip_address(host)
    except ValueError:
        if "." not in host or host.endswith((".local", ".internal", ".localhost")):
            raise ValueError("仅支持公开网页")
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("仅支持公开网页")
    return value


class FetchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=8192, description="待阅读的公开 HTTP/HTTPS 网页，不得含凭据或私有信息")
    validate_url = field_validator("url")(_public_url)


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str
    relevant_content: str
    raw_content: str
    score: FiniteFloat | None
    score_max: int
    site_name: str | None
    publish_time: str | None
    validate_url = field_validator("url")(_public_url)


async def execute(request: SearchInput | FetchInput, provider: ProviderId, api_key: SecretStr) -> dict:
    spec = PROVIDERS[provider]
    if isinstance(request, SearchInput):
        endpoint = spec.search_url
        payload = _search_payload(provider, request)
    else:
        if not spec.fetch_url:
            raise WebError("该供应商不支持网页抓取")
        endpoint = spec.fetch_url
        if provider == "tavily":
            payload = {"urls": [request.url], "format": "markdown", "extract_depth": "basic"}
        else:
            payload = {"url": request.url}

    started = perf_counter()
    key = api_key.get_secret_value()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False, follow_redirects=False) as client:
            response = await client.post(endpoint, headers={"Authorization": f"Bearer {key}"}, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError
        if isinstance(request, SearchInput):
            result = _search_result(provider, request, data)
        else:
            result = _fetch_result(provider, request, data)
        # 即使上游成功响应意外回显凭据，也不能把它写进工具事件或检查点。
        if json.dumps(key)[1:-1] in json.dumps(result, ensure_ascii=False):
            raise ValueError
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise ProviderError("请检查 API Key 和服务权限") from None
        if status in (402, 429, 432, 433):
            raise ProviderError("供应商额度不足或请求过于频繁") from None
        raise ProviderError("网页供应商拒绝请求") from None
    except httpx.TimeoutException:
        raise ProviderError("网页服务请求超时") from None
    except httpx.RequestError:
        raise ProviderError("无法连接网页服务") from None
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError("网页服务返回的结果无效") from None
    return {**result, "provider": provider, "response_time": perf_counter() - started}


def _search_payload(provider: ProviderId, request: SearchInput) -> dict:
    query = request.query
    period = request.time_range
    if provider == "tavily":
        if request.count > 20:
            raise WebError("Tavily 最多返回 20 条结果")
        payload = {
            "query": query, "max_results": request.count, "search_depth": "basic",
            "auto_parameters": False, "include_answer": False,
            "include_raw_content": request.content_format if request.include_raw_content else False,
            "include_domains": request.sites or [], "exclude_domains": request.block_hosts or [],
        }
        if period in _PERIODS:
            payload["time_range"] = _PERIODS[period][0]
        elif period:
            payload["start_date"], payload["end_date"] = period.split("..")
        return payload

    if provider == "deepseek":
        if request.sites:
            query += " " + " OR ".join(f"site:{domain}" for domain in request.sites)
        for domain in request.block_hosts or []:
            query += f" -site:{domain}"
        if period in _PERIODS:
            query += f" after:{date.today() - timedelta(days=_PERIODS[period][1])}"
        elif period:
            start, end = period.split("..")
            query += f" after:{start} before:{end}"
        if len(query) > 128:
            raise WebError("DeepSeek 搜索词及筛选条件最多 128 个字符")
        if request.include_raw_content and request.content_format != "markdown":
            raise WebError("DeepSeek 仅支持 Markdown 正文")
        return {"query": query, "count": request.count, "need_content": request.include_raw_content}

    if len(query) > 100:
        raise WebError("豆包搜索词最多 100 个字符")
    filters = {"NeedUrl": True}
    if request.sites:
        filters["Sites"] = "|".join(request.sites)
    if request.block_hosts:
        filters["BlockHosts"] = "|".join(request.block_hosts)
    payload = {
        "Query": query, "SearchType": "web", "Count": request.count,
        "Filter": filters, "ContentFormats": request.content_format,
    }
    if period:
        payload["TimeRange"] = period
    return payload


def _search_result(provider: ProviderId, request: SearchInput, data: dict) -> dict:
    if provider == "doubao":
        if data.get("ResponseMetadata", {}).get("Error"):
            raise ProviderError("豆包搜索失败，请检查权限和额度")
        items = data["Result"]["WebResults"]
    else:
        items = data["results"]
    if not isinstance(items, list):
        raise ValueError

    results = []
    for item in items[:request.count]:
        if provider == "doubao":
            entry = SearchResult(
                title=item["Title"], url=item["Url"], snippet=item.get("Snippet") or "",
                relevant_content=item.get("Summary") or "",
                raw_content=(item.get("Content") or "") if request.include_raw_content else "",
                score=item.get("RankScore"), score_max=1,
                site_name=item.get("SiteName"), publish_time=item.get("PublishTime"),
            )
        else:
            tavily = provider == "tavily"
            raw = item.get("raw_content" if tavily else "content")
            entry = SearchResult(
                title=item["title"], url=item["url"], snippet=item.get("snippet") or "",
                relevant_content=item.get("content" if tavily else "summary") or "",
                raw_content=(raw or "") if request.include_raw_content else "",
                score=item.get("score" if tavily else "rerank_score"), score_max=1 if tavily else 3,
                site_name=item.get("site_name"), publish_time=item.get("published_date" if tavily else "date"),
            )
        results.append(entry.model_dump())
    return {"query": request.query, "results": results}


def _fetch_result(provider: ProviderId, request: FetchInput, data: dict) -> dict:
    item = data["results"][0] if provider == "tavily" else data
    content = item.get("raw_content" if provider == "tavily" else "content")
    title = item.get("title") or ""
    if not isinstance(content, str) or not content.strip() or not isinstance(title, str):
        raise ProviderError("未返回网页正文")
    return {"title": title, "url": request.url, "content": content, "format": "markdown"}
