"""无状态知识库 MCP 入口。仅此路径接受单库凭证，不复用登录身份。"""

import json
import re
from hashlib import sha256

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.configs import config
from backend.infrastructure.database import session_context
from backend.infrastructure.observability import logger
from backend.services.knowledge_service.mcp import KEY_PREFIX, TOOLS, resolve_grant, run_tool


class KnowledgeMcpTransport:
    """在 JWT 中间件之前分派精确路径。普通 REST 端点仍走原有认证。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["path"] != "/api/mcp":
            return await self.app(scope, receive, send)
        await scope["app"].state.knowledge_mcp(scope, receive, send)


async def _authenticate(request: Request) -> str | None:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1:
        return None
    scheme, _, token = headers[0].partition(" ")
    if scheme.lower() != "bearer" or not re.fullmatch(KEY_PREFIX + r"[A-Za-z0-9_-]{43}", token):
        return None
    digest = sha256(token.encode()).hexdigest()
    try:
        async with session_context() as db:
            await resolve_grant(db, digest)
    except (PermissionError, LookupError, ValueError):
        return None
    return digest


class KnowledgeMcp:
    def __init__(self):
        self.server = Server("Agent Stack Knowledge")
        self.server.list_tools()(self.list_tools)
        self.server.call_tool(validate_input=False)(self.call_tool)
        self.manager = StreamableHTTPSessionManager(
            self.server,
            stateless=True,
            json_response=True,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[host.strip() for host in config.knowledge_mcp_allowed_hosts.split(",") if host.strip()],
                allowed_origins=[],
            ),
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        request = Request(scope, receive)
        if "origin" in request.headers or len(request.headers.getlist("host")) != 1:
            return await JSONResponse({"detail": "Invalid origin or host"}, status_code=403)(scope, receive, send)
        digest = await _authenticate(request)
        if not digest:
            return await JSONResponse(
                {"detail": "需要有效的知识库 MCP 密钥"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
        request.state.knowledge_mcp_digest = digest
        # 后续传输、工具与 SDK 日志无需接触明文密钥。
        scope = {**scope, "headers": [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"]}
        await self.manager.handle_request(scope, receive, send)

    async def list_tools(self) -> list[types.Tool]:
        return [
            types.Tool(
                name=name,
                description=description,
                inputSchema=model.model_json_schema(),
                annotations=types.ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
                ),
            )
            for name, (model, description) in TOOLS.items()
        ]

    async def call_tool(self, name: str, arguments: dict) -> types.CallToolResult:
        try:
            digest = self.server.request_context.request.state.knowledge_mcp_digest
            async with session_context() as db:
                result = await run_tool(db, digest, name, arguments)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False, allow_nan=False))],
                structuredContent={"knowledge_bases": result} if name == "list_kbs" else result,
            )
        except (LookupError, PermissionError):
            message = "资源不存在或已不可见，请重新调用 list_kbs。"
        except (TimeoutError, ValueError):
            message = "请检查参数和文档能力。search_file 至少需要一个条件，find_kb_document 需要有效模式。"
        except Exception as exc:
            # 底层连接和存储错误可能包含凭据、内部地址或对象名。
            logger.warning("知识库 MCP 调用失败，异常类型 %s", type(exc).__name__)
            message = "知识库暂时不可用，请稍后重试。"
        return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])
