"""个人、共享 Skill 使用相同的资源接口，确认安装时区分授权。"""

import asyncio
from collections.abc import Sequence
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AdminUser, AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.agent_service.execution.skill_receipts import review_skill_tool
from backend.services.agent_service.repositories import AgentRepository
from backend.services.extension_service.skills.package import MAX_BYTES
from backend.services.extension_service.skills.service import BuiltinSkillSummary, ExpiredDraft, SkillConflict, SkillService

from .schemas import (
    SkillComparison,
    SkillDetail,
    SkillDraft,
    SkillHistory,
    SkillInstall,
    SkillPatch,
    SkillSummary,
    SkillToolReview,
    SkillVersionRequest,
    SkillVersionSummary,
)

router = APIRouter(prefix="/skills", tags=["Skills"])


async def _service(db: AsyncSession = Depends(get_db)):
    try:
        yield SkillService(db)
    except SkillConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ExpiredDraft as exc:
        raise HTTPException(410, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, "无权修改此 Skill") from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except UnicodeError as exc:
        raise HTTPException(422, "无效的 UTF-8 文件") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


Service = Annotated[SkillService, Depends(_service)]
ExpectedRevision = Annotated[str, Query(min_length=1, max_length=32)]


@router.get("")
async def list_skills(current_user: AuthenticatedUser, service: Service) -> list[SkillSummary]:
    return await service.list_skills(current_user)


@router.get("/accessible")
async def accessible_skills(
    current_user: AuthenticatedUser, service: Service, agent_slug: str | None = None
) -> Sequence[SkillSummary | BuiltinSkillSummary]:
    if agent_slug is None:
        return await service.list_skills(current_user, accessible=True)
    agent = await AgentRepository(service.db).get_by_slug(agent_slug)
    if agent is None or not agent.enabled:
        return []
    return await service.list_agent_skills(current_user, agent)


@router.post("/import/prepare", status_code=201)
async def prepare(file: UploadFile, current_user: AuthenticatedUser, service: Service) -> SkillDraft:
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "文件不能超过 8 MiB")
    return await service.prepare(current_user, file.filename or "", data)


@router.post("/personal/install-drafts/{draft_id}/confirm", status_code=201)
async def install_personal(
    draft_id: str, options: SkillInstall, current_user: AuthenticatedUser, service: Service
) -> SkillDetail:
    return await service.install(current_user, draft_id, options, shared=False)


@router.post("/install-drafts/{draft_id}/confirm", status_code=201)
async def install_shared(
    draft_id: str, options: SkillInstall, current_user: AdminUser, service: Service
) -> SkillDetail:
    return await service.install(current_user, draft_id, options, shared=True)


@router.get("/tools/receipts/{receipt_id}")
async def review_receipt(
    receipt_id: str, current_user: AuthenticatedUser, service: Service, response: Response,
) -> SkillToolReview:
    response.headers["Cache-Control"] = "no-store"
    return await review_skill_tool(service, current_user, receipt_id)


@router.post("/tools/receipts/{receipt_id}/confirm")
async def confirm_receipt(
    receipt_id: str, current_user: AuthenticatedUser, service: Service,
) -> SkillToolReview:
    return await review_skill_tool(service, current_user, receipt_id, confirm=True)


@router.get("/{slug}/content")
async def detail(slug: str, current_user: AuthenticatedUser, service: Service) -> SkillDetail:
    return await service.detail(current_user, slug)


@router.get("/{slug}/versions")
async def list_versions(slug: str, current_user: AuthenticatedUser, service: Service, response: Response) -> SkillHistory:
    response.headers["Cache-Control"] = "no-store"
    return await service.list_versions(current_user, slug)


@router.post("/{slug}/versions", status_code=201)
async def release_version(
    slug: str, body: SkillVersionRequest, current_user: AuthenticatedUser, service: Service
) -> SkillVersionSummary:
    return await service.release_version(current_user, slug, body.expected_revision)


@router.get("/{slug}/versions/{version}/compare")
async def compare_version(
    slug: str,
    version: str,
    expected_revision: ExpectedRevision,
    current_user: AuthenticatedUser,
    service: Service,
    response: Response,
    target: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
) -> SkillComparison:
    response.headers["Cache-Control"] = "no-store"
    return await service.compare_version(current_user, slug, version, expected_revision, target)


@router.post("/{slug}/versions/{version}/restore")
async def restore_version(
    slug: str, version: str, body: SkillVersionRequest, current_user: AuthenticatedUser, service: Service
) -> SkillDetail:
    return await service.restore_version(current_user, slug, version, body.expected_revision)


@router.delete("/{slug}/versions/{version}", status_code=204)
async def delete_version(
    slug: str, version: str, expected_revision: ExpectedRevision, current_user: AuthenticatedUser, service: Service
) -> Response:
    await service.delete_version(current_user, slug, version, expected_revision)
    return Response(status_code=204)


@router.get("/{slug}/file", response_class=Response)
async def read_file(slug: str, path: str, current_user: AuthenticatedUser, service: Service) -> Response:
    package = await service.package(current_user, slug)
    data = package.files().get(path)
    if data is None:
        raise HTTPException(404, "文件不存在")
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": "attachment"})


@router.get("/{slug}/export", response_class=Response)
async def export(slug: str, current_user: AuthenticatedUser, service: Service) -> Response:
    package = await service.package(current_user, slug)
    data = await asyncio.to_thread(package.archive)
    return Response(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{package.slug}.zip"'},
    )


@router.patch("/{slug}")
async def update(slug: str, patch: SkillPatch, current_user: AuthenticatedUser, service: Service) -> SkillDetail:
    return await service.update(current_user, slug, patch)


@router.delete("/{slug}", status_code=204)
async def delete(
    slug: str,
    expected_revision: ExpectedRevision,
    current_user: AuthenticatedUser,
    service: Service,
) -> Response:
    await service.delete(current_user, slug, expected_revision)
    return Response(status_code=204)
