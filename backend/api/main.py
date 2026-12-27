import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi

from backend.api.knowledge_mcp import KnowledgeMcpTransport
from backend.api.lifespan import lifespan
from backend.api.middleware import AuthMiddleware
from backend.api.middleware.auth import PERSONAL_KEY_OPERATIONS
from backend.api.middleware.diagnostics import DiagnosticsMiddleware
from backend.api.router import api_router

SWAGGER_UI_PARAMETERS = {
    "displayRequestDuration": True,
    # Swagger 同时支持个人密钥，不在浏览器持久保存认证输入。
    "persistAuthorization": False,
}

PUBLIC_OPENAPI_OPERATIONS = {
    ("/api/auth/register", "post"),
    ("/api/auth/login", "post"),
}

app = FastAPI(
    title="multi-agent-s2c",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(AuthMiddleware)
app.add_middleware(DiagnosticsMiddleware)
app.add_middleware(KnowledgeMcpTransport)

app.include_router(api_router, prefix="/api")


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema

    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
    )
    components = openapi_schema.setdefault("components", {})
    security_schemes = components.setdefault("securitySchemes", {})
    security_schemes["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
        "description": "Use the access_token returned by /api/auth/login.",
    }

    security_schemes["PersonalApiKey"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "amk_…",
        "description": "仅支持对应权限的个人 API 密钥。可在设置中创建和撤销。",
    }

    for path, operations in openapi_schema.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method, operation in operations.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            if (path, method.lower()) in PUBLIC_OPENAPI_OPERATIONS:
                continue
            security = operation.setdefault("security", [])
            if {"AppKey": []} in security:
                continue
            if {"BearerAuth": []} not in security:
                security.append({"BearerAuth": []})
            if scope := PERSONAL_KEY_OPERATIONS.get((method.upper(), path)):
                security.append({"PersonalApiKey": []})
                operation["x-personal-key-access"] = scope

    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


@app.get("/swagger", include_in_schema=False)
async def swagger_ui():
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - Swagger UI",
        swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
    )


if __name__ == "__main__":
    uvicorn.run("backend.api.main:app", host="localhost", port=5050, reload=True)
