"""无状态知识库 MCP 入口。仅此路径接受单库凭证，不复用登录身份。"""

import json
import re
from hashlib import sha256

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from fastmcp.tools import Tool, ToolResult
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.configs import config
from backend.infrastructure.database import session_context
from backend.infrastructure.observability import logger
from backend.services.knowledge_service.mcp import KEY_PREFIX, TOOLS, resolve_grant, run_tool

MCP_PATH = "/api/mcp"


class KnowledgeMcpTransport:
    """在 JWT 中间件之前分派精确路径。普通 REST 端点仍走原有认证。"""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["path"] != MCP_PATH:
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


class KnowledgeTool(Tool):
    """工具声明和严格参数校验共用知识库服务的模型。"""

    async def run(self, arguments: dict) -> ToolResult:
        try:
            digest = get_http_request().state.knowledge_mcp_digest
            async with session_context() as db:
                result = await run_tool(db, digest, self.name, arguments)
            return ToolResult(
                content=json.dumps(result, ensure_ascii=False, allow_nan=False),
                structured_content={"knowledge_bases": result} if self.name == "list_kbs" else result,
            )
        except (LookupError, PermissionError):
            message = "资源不存在或已不可见，请重新调用 list_kbs。"
        except (TimeoutError, ValueError):
            message = "请检查参数和文档能力。search_file 至少需要一个条件，find_kb_document 需要有效模式。"
        except Exception as exc:
            # 底层连接和存储错误可能包含凭据、内部地址或对象名。
            logger.warning("知识库 MCP 调用失败，异常类型 %s", type(exc).__name__)
            message = "知识库暂时不可用，请稍后重试。"
        return ToolResult(is_error=True, content=message)


class KnowledgeMcp:
    def __init__(self):
        hosts = [host.strip() for host in config.knowledge_mcp_allowed_hosts.split(",") if host.strip()]
        # FastMCP 的 allowed_hosts 会追加默认回环地址，保留部署方配置的精确白名单。
        self.security = TransportSecurityMiddleware(TransportSecuritySettings(allowed_hosts=hosts))
        server = FastMCP("Agent Stack Knowledge", mask_error_details=True, strict_input_validation=False)
        for name, (model, description) in TOOLS.items():
            server.add_tool(KnowledgeTool(
                name=name,
                description=description,
                parameters=model.model_json_schema(),
                annotations=ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
                ),
            ))
        self.http = server.http_app(path=MCP_PATH, stateless_http=True, json_response=True, allowed_hosts=hosts)

    def lifespan(self):
        return self.http.lifespan(self.http)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        request = Request(scope, receive)
        if "origin" in request.headers or len(request.headers.getlist("host")) != 1:
            return await JSONResponse({"detail": "Invalid origin or host"}, status_code=403)(scope, receive, send)
        digest = await _authenticate(request)
        if not digest:
            return await JSONResponse(
                {"detail": "需要有效的知识库 MCP 密钥"}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )(scope, receive, send)
        refusal = await self.security.validate_request(request, is_post=request.method == "POST")
        if refusal is not None:
            return await refusal(scope, receive, send)
        # 只向当前 FastMCP 请求传递摘要，不向工具和传输日志暴露明文密钥。
        scope = {
            **scope,
            "state": {**scope.get("state", {}), "knowledge_mcp_digest": digest},
            "headers": [(k, v) for k, v in scope["headers"] if k.lower() != b"authorization"],
        }
        await self.http(scope, receive, send)
