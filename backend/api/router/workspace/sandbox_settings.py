"""登录用户只能调整本人的沙箱限制。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.sandbox import settings as sandbox_settings_service
from backend.services.agent_service.repositories import sandbox_settings

from .schemas import SandboxDisk, SandboxPreferences, SandboxStatus

router = APIRouter(prefix="/settings")


@router.get("")
async def read_settings(current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)) -> sandbox_settings.SandboxLimits:
    return await sandbox_settings.get_limits(db, str(current_user.uid))


@router.put("")
async def update_settings(
    payload: SandboxPreferences, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db),
) -> sandbox_settings.SandboxLimits:
    try:
        return await sandbox_settings.save_limits(db, str(current_user.uid), payload.execute_seconds, payload.idle_seconds)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("")
async def reset_settings(current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)) -> sandbox_settings.SandboxLimits:
    return await sandbox_settings.reset_limits(db, str(current_user.uid))


@router.get("/status", response_model=SandboxStatus)
async def status(current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await sandbox_settings_service.status(db, str(current_user.uid))


Generation = Annotated[str, Path(pattern="^[a-f0-9]{64}$")]


async def _manage(db: AsyncSession, uid: str, generation: str, *, rebuild: bool):
    try:
        return await sandbox_settings_service.manage(db, uid, generation, rebuild=rebuild)
    except BlockingIOError as exc:
        raise HTTPException(status_code=409, detail="环境正忙、已更换或不支持此操作，请刷新后重试") from exc
    except (TimeoutError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="无法确认环境操作结果，请刷新状态") from exc


@router.post("/{generation}/disk-usage", response_model=SandboxDisk)
async def disk_usage(generation: Generation, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)):
    return await _manage(db, str(current_user.uid), generation, rebuild=False)


@router.post("/{generation}/rebuild", status_code=204)
async def rebuild(generation: Generation, current_user: AuthenticatedUser, db: AsyncSession = Depends(get_db)) -> Response:
    await _manage(db, str(current_user.uid), generation, rebuild=True)
    return Response(status_code=204)
