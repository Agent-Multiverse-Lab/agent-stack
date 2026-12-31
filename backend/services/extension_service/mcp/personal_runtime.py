"""用独立的 MCP 会话完成连接检查、运行时发现与调用，不写全局工具注册表。"""

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool
from mcp.client.session import ClientSession
from mcp.types import PaginatedRequestParams, Tool
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import session_context
from backend.infrastructure.observability import logger
from backend.services.knowledge_service.url_fetcher import SSRFGuardTransport

from .client import _CALL_SEMAPHORE, _CONNECT_TIMEOUT_SECONDS, _TOOL_CALL_TIMEOUT_SECONDS
from .models import PersonalMcp
from .personal import (
    ConnectionFailed,
    NeedAuthorization,
    PersonalView,
    Settings,
    enabled_servers,
    endpoint_policy,
    read_secrets,
    server_name,
    store_secrets,
    view,
)
from .personal_oauth import ensure_current
from .personal_repository import RevisionConflict, require_owned


@dataclass(frozen=True)
class Route:
    uid: str
    slug: str
    revision: str
    settings: Settings

    @classmethod
    def from_row(cls, row: PersonalMcp):
        return cls(row.uid, row.slug, row.revision, Settings.model_validate(row.settings))

    @property
    def prefix(self) -> str:
        return server_name(self.slug) + "_"


def _generation(row: PersonalMcp) -> bytes:
    # OAuth 刷新仅替换密文，不改变工具持有的配置修订。
    return hashlib.sha256(row.encrypted.encode()).digest()


def _check_schema(schema) -> None:
    """仅允许文档内引用，避免工具参数或结果校验触发额外网络读取。"""
    if isinstance(schema, dict):
        for key, child in schema.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and isinstance(child, str) and not child.startswith("#"):
                raise ConnectionFailed
            _check_schema(child)
    elif isinstance(schema, list):
        for child in schema:
            _check_schema(child)


class Exchange:
    """一次发现或调用独占客户端，工具闭包只保留路由与远端定义。"""

    def __init__(self, route: Route, *, checking: bool = False):
        self.route = route
        self.checking = checking
        self.denied: bytes | None = None
        self._sensitive: set[str] = set()

    async def _authenticate(self, request: httpx.Request) -> None:
        route = self.route
        settings = route.settings
        policy = endpoint_policy(settings.url, settings.transport, settings.auth_mode)
        if settings.transport == "sse" and request.method == "POST":
            # SSE 服务器返回的消息 URL 只能带会话查询串，主机和路径由部署方确定。
            if request.url.copy_with(query=None) != httpx.URL(policy["sse_post_url"]):
                raise ConnectionFailed
        elif request.url != httpx.URL(settings.url):
            raise ConnectionFailed
        async with session_context() as db:
            row = await require_owned(
                db, route.uid, route.slug, route.revision, lock=settings.auth_mode == "oauth",
            )
            if row.settings != settings.model_dump() or (not row.enabled and not self.checking):
                raise ConnectionFailed
            data = read_secrets(row)
            try:
                if settings.auth_mode != "none" and not data.get("token"):
                    raise NeedAuthorization
                if settings.auth_mode == "oauth":
                    await ensure_current(row, data)
            except NeedAuthorization:
                self.denied = _generation(row)
                raise
            request.extensions["personal_mcp_generation"] = _generation(row)
            if settings.auth_mode in ("bearer", "oauth"):
                request.headers["Authorization"] = "Bearer " + data["token"]
            elif settings.api_key_header:
                request.headers[settings.api_key_header] = data["token"]
            for key, header in settings.variables.items():
                request.headers[header] = data["values"][key]
            self._sensitive.update(data.get("values", {}).values())
            if data.get("token"):
                self._sensitive.add(data["token"])

    async def _response(self, response: httpx.Response) -> None:
        if response.status_code == 401:
            self.denied = response.request.extensions["personal_mcp_generation"]
        if response.is_redirect or response.is_error:
            await response.aclose()
            raise ConnectionFailed

    def _client(self, *, headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=headers, timeout=timeout, follow_redirects=False, trust_env=False,
            transport=SSRFGuardTransport(trust_env=False),
            event_hooks={"request": [self._authenticate], "response": [self._response]},
        )

    def session(self):
        connection = {
            "transport": self.route.settings.transport, "url": self.route.settings.url,
            "httpx_client_factory": self._client,
        }
        return MultiServerMCPClient({self.route.slug: connection}).session(self.route.slug)

    def check_output(self, value) -> None:
        # 拒绝把服务直接回显的个人凭据带入工具定义、模型上下文或审计。
        encoded = json.dumps(value, ensure_ascii=False, default=str)
        for item in self._sensitive:
            literal = json.dumps(item)[1:-1]
            # 单字符地区码、数字等短值只匹配独立内容，不能误伤普通字段名。
            if (literal in encoded if len(item) >= 4 else re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", encoded)):
                raise ConnectionFailed

    async def definitions(self, session: ClientSession) -> dict[str, Tool]:
        tools = {}
        cursor = None
        for _ in range(16):
            result = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
            for tool in result.tools:
                if (
                    len(tools) >= 128 or tool.name in tools
                    or not re.fullmatch(r"[a-zA-Z0-9_-]+", tool.name)
                    or len(self.route.prefix + tool.name) > 64
                ):
                    raise ConnectionFailed
                self.check_output(tool.model_dump())
                _check_schema(tool.inputSchema)
                _check_schema(tool.outputSchema)
                tools[tool.name] = tool
            cursor = result.nextCursor
            if not cursor:
                return tools
        raise ConnectionFailed

    async def discover(self) -> list[Tool]:
        async with asyncio.timeout(_CONNECT_TIMEOUT_SECONDS), _CALL_SEMAPHORE, self.session() as session:
            tools = await self.definitions(session)
        if self.denied:
            raise NeedAuthorization
        return list(tools.values())


def _invalidate(row: PersonalMcp, denied: bytes) -> None:
    if denied != _generation(row):
        raise RevisionConflict
    data = read_secrets(row)
    store_secrets(row, {"values": data["values"]} if data.get("values") else {})
    row.revision = uuid4().hex
    row.enabled = False
    row.status = "reconnect_required"
    row.tools = []


async def check(db: AsyncSession, uid: str, slug: str, revision: str) -> PersonalView:
    """只初始化并列工具。网络等待期间释放事务，返回后用原修订复核。"""
    row = await require_owned(db, uid, slug, revision, lock=False)
    exchange = Exchange(Route.from_row(row), checking=True)
    await db.commit()
    try:
        tools = await exchange.discover()
    except Exception:
        tools = None
    row = await require_owned(db, uid, slug, revision)
    row.checked_at = datetime.now(UTC)
    if exchange.denied:
        _invalidate(row, exchange.denied)
    elif tools is None:
        row.revision = uuid4().hex
        row.status = "failed"
        row.enabled = False
        row.tools = []
    else:
        row.revision = uuid4().hex
        row.status = "connected"
        row.tools = sorted(exchange.route.prefix + tool.name for tool in tools)
    await db.flush()
    return view(row)


async def _report_denial(exchange: Exchange) -> None:
    if not exchange.denied:
        return
    route = exchange.route
    try:
        async with session_context() as db:
            row = await require_owned(db, route.uid, route.slug, route.revision)
            _invalidate(row, exchange.denied)
    except (LookupError, RevisionConflict):
        pass


def _wrap(route: Route, tool: Tool) -> BaseTool:
    async def invoke(**arguments):
        exchange = Exchange(route)
        try:
            async with asyncio.timeout(_TOOL_CALL_TIMEOUT_SECONDS), _CALL_SEMAPHORE, exchange.session() as session:
                # SDK 会使用当前会话列表里的输出架构校验结果，先确认工具仍存在并检查本次架构。
                current = (await exchange.definitions(session)).get(tool.name)
                if current is None or current.inputSchema != tool.inputSchema:
                    raise ConnectionFailed
                native = convert_mcp_tool_to_langchain_tool(session, current)
                content, artifact = await native.coroutine(**arguments)
                exchange.check_output([content, artifact])
                return content, artifact
        except Exception:
            await _report_denial(exchange)
            raise ToolException("个人 MCP 工具调用失败，请检查授权与连接。") from None

    return StructuredTool(
        name=route.prefix + tool.name, description=tool.description or tool.name, args_schema=tool.inputSchema,
        metadata={"mcp_server": server_name(route.slug)},
        coroutine=invoke, response_format="content_and_artifact", handle_tool_error=True,
    )


async def _load(route: Route) -> list[BaseTool]:
    exchange = Exchange(route)
    try:
        return [_wrap(route, tool) for tool in await exchange.discover()]
    except Exception:
        await _report_denial(exchange)
        logger.warning("个人 MCP 发现失败，跳过该服务")
        return []


async def with_personal_tools(context, shared) -> tuple[BaseTool, ...]:
    """显式选择只使用部署清单，空选择才包含本人已验证并主动启用的连接。"""
    if context.mcps or not config.mcp_personal_endpoints or not context.uid:
        return tuple(shared)
    async with session_context() as db:
        routes = [Route.from_row(row) for row in await enabled_servers(db, context.uid)]
    discovered = await asyncio.gather(*(_load(route) for route in routes))
    occupied = {tool.name for tool in shared}
    return (*shared, *(tool for group in discovered for tool in group if tool.name not in occupied))
