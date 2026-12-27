"""当前 API 进程的故障排查信息。"""

import platform
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from backend.api.dependencies.auth import AdminUser
from backend.api.middleware.diagnostics import RequestEvent, recent_requests
from backend.configs import config

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


class Diagnostics(BaseModel):
    sampled_at: datetime
    settings: dict[str, bool | int | str]
    events: list[RequestEvent]


@router.get("/diagnostics")
async def diagnostics(admin: AdminUser, request: Request, response: Response) -> Diagnostics:
    response.headers["Cache-Control"] = "private, no-store"
    return Diagnostics(
        sampled_at=datetime.now(UTC),
        settings={
            "python": platform.python_version(),
            "api_version": request.app.version,
            "enable_run_queue": config.enable_run_queue,
            "max_cooperation_depth": config.max_cooperation_depth,
            "max_cooperation_concurrency": config.max_cooperation_concurrency,
            "task_timeout_seconds": config.task_timeout_seconds,
            "arq_max_jobs": config.arq_max_jobs,
            "embedding_batch_size": config.embedding_batch_size,
            "rerank_candidate_limit": config.rerank_candidate_limit,
            "chat_model_configured": bool(config.default_chat_model),
            "embedding_configured": bool(config.embed_model),
            "reranking_configured": bool(config.rerank_model),
        },
        events=recent_requests(),
    )
