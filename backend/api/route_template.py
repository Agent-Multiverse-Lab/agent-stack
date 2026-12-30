"""获取框架匹配的路由模板，避免从请求 URL 推断授权范围或记录参数值。"""

from starlette.types import Scope


def matched_route_path(scope: Scope) -> str | None:
    # include_router 保留原始路由，完整前缀位于当前请求的有效上下文。
    route = scope.get("fastapi", {}).get("effective_route_context")
    if route is None:
        route = scope.get("route")
    return getattr(route, "path", None)
