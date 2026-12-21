"""可选地只读解析 v0.8.0 路由声明，核对工作台实际注册的方法及路径。"""

import ast
import os
from pathlib import Path

import pytest
from fastapi import FastAPI


def test_route_surface():
    reference = os.getenv("YUXI_V080_ROOT")
    if not reference:
        pytest.skip("需指定 YUXI_V080_ROOT 以读取正式版路由")
    from backend.api.router import api_router

    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    paths = app.openapi()["paths"]
    prefixes = {"knowledge": "knowledge", "knowledge_dashboard": "dashboard", "graph": "graph", "evaluation": "evaluation"}
    router_dir = Path(reference) / "backend/yuxi/api/routers/knowledge"
    assert router_dir.is_dir()
    operations = set()
    for file in router_dir.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute) or not decorator.args:
                    continue
                prefix = prefixes.get(getattr(decorator.func.value, "id", None))
                if prefix:
                    path = ast.literal_eval(decorator.args[0]).replace(":path}", "}")
                    operations.add((decorator.func.attr, f"/api/{prefix}{path}"))
    assert len(operations) == 67
    assert not {(method, path) for method, path in operations if method not in paths.get(path, {})}
