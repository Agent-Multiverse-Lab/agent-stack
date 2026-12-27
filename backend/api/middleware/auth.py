from fastapi import HTTPException, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from backend.database.personal_keys import KeyAccess
from backend.service.personal_keys import KEY_PREFIX, key_digest
from backend.utils.auth import decode_access_token

# 精确到方法和路径，新增同级路由不自动获得授权。
PERSONAL_KEY_OPERATIONS: dict[tuple[str, str], KeyAccess] = {
    ("GET", "/api/v1/agents/"): "agents",
    ("GET", "/api/v1/knowledge/tools/list_kbs"): "knowledge",
    ("POST", "/api/v1/knowledge/tools/query_kb"): "knowledge",
}


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        headers = request.headers.getlist("Authorization")
        if not headers:
            return await call_next(request)
        if len(headers) != 1:
            return JSONResponse(status_code=401, content={"detail": "Ambiguous authorization header."})

        scheme, _, token = headers[0].partition(" ")
        if scheme.lower() != "bearer" or not token:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Invalid authorization header."},
            )

        if token.startswith(KEY_PREFIX):
            if (request.method, request.scope["path"]) not in PERSONAL_KEY_OPERATIONS:
                return JSONResponse(status_code=403, content={"detail": "Personal API keys are not allowed here."})
            request.state.personal_key_digest = key_digest(token)
            return await call_next(request)

        try:
            payload = decode_access_token(token)
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
            )

        request.state.auth_payload = payload
        return await call_next(request)
