"""核对知识库工作台的必备方法与路径，允许增加路由。"""

from fastapi import FastAPI

from backend.api.router import api_router

REQUIRED_OPERATIONS = {
    "GET /api/dashboard/stats/knowledge",
    "DELETE /api/evaluation/datasets/{dataset_id}",
    "GET /api/evaluation/datasets/{dataset_id}/download",
    "GET /api/evaluation/knowledge-bases/{kb_id}/datasets",
    "GET /api/evaluation/knowledge-bases/{kb_id}/datasets/{dataset_id}",
    "POST /api/evaluation/knowledge-bases/{kb_id}/datasets/{dataset_id}/resume",
    "POST /api/evaluation/knowledge-bases/{kb_id}/datasets/generate",
    "POST /api/evaluation/knowledge-bases/{kb_id}/datasets/upload",
    "POST /api/evaluation/knowledge-bases/{kb_id}/runs",
    "GET /api/evaluation/knowledge-bases/{kb_id}/runs",
    "GET /api/evaluation/knowledge-bases/{kb_id}/runs/{run_id}",
    "DELETE /api/evaluation/knowledge-bases/{kb_id}/runs/{run_id}",
    "GET /api/graph/labels",
    "GET /api/graph/list",
    "GET /api/graph/stats",
    "GET /api/graph/subgraph",
    "GET /api/knowledge/chunk-presets",
    "POST /api/knowledge/files/fetch-url",
    "POST /api/knowledge/files/import-workspace",
    "GET /api/knowledge/files/supported-types",
    "POST /api/knowledge/files/upload",
    "POST /api/knowledge/generate-description",
    "GET /api/knowledge/knowledge-bases",
    "POST /api/knowledge/knowledge-bases",
    "GET /api/knowledge/knowledge-bases/{kb_id}",
    "PUT /api/knowledge/knowledge-bases/{kb_id}",
    "DELETE /api/knowledge/knowledge-bases/{kb_id}",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}",
    "DELETE /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/basic",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/content",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/download",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/markdown",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/markdown",
    "PUT /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/move",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/{doc_id}/reparse",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/add",
    "DELETE /api/knowledge/knowledge-bases/{kb_id}/documents/batch",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/exists",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/index",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/index-pending",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/parse",
    "POST /api/knowledge/knowledge-bases/{kb_id}/documents/parse-pending",
    "GET /api/knowledge/knowledge-bases/{kb_id}/documents/search",
    "GET /api/knowledge/knowledge-bases/{kb_id}/export",
    "POST /api/knowledge/knowledge-bases/{kb_id}/folders",
    "PUT /api/knowledge/knowledge-bases/{kb_id}/folders/{folder_id}/rename",
    "POST /api/knowledge/knowledge-bases/{kb_id}/graph-build/config",
    "GET /api/knowledge/knowledge-bases/{kb_id}/graph-build/failed-chunks",
    "POST /api/knowledge/knowledge-bases/{kb_id}/graph-build/files/{file_id}/clear",
    "GET /api/knowledge/knowledge-bases/{kb_id}/graph-build/files/{file_id}/status",
    "POST /api/knowledge/knowledge-bases/{kb_id}/graph-build/index",
    "POST /api/knowledge/knowledge-bases/{kb_id}/graph-build/reconcile",
    "POST /api/knowledge/knowledge-bases/{kb_id}/graph-build/reset",
    "GET /api/knowledge/knowledge-bases/{kb_id}/graph-build/status",
    "GET /api/knowledge/knowledge-bases/{kb_id}/images/{object_path}",
    "POST /api/knowledge/knowledge-bases/{kb_id}/query",
    "PUT /api/knowledge/knowledge-bases/{kb_id}/query-params",
    "GET /api/knowledge/knowledge-bases/{kb_id}/query-params",
    "POST /api/knowledge/knowledge-bases/{kb_id}/query-test",
    "POST /api/knowledge/knowledge-bases/{kb_id}/sample-questions",
    "GET /api/knowledge/knowledge-bases/{kb_id}/sample-questions",
    "GET /api/knowledge/knowledge-bases/accessible",
    "GET /api/knowledge/stats",
    "GET /api/knowledge/types",
}


def test_route_surface():
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    paths = app.openapi()["paths"]
    operations = {f"{method.upper()} {path}" for path, methods in paths.items() for method in methods}
    assert len(REQUIRED_OPERATIONS) == 67
    assert not REQUIRED_OPERATIONS - operations
