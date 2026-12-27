"""登录用户仅管理本人名下的应用。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import agent_response
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import ApiApplication
from backend.services.agent_service import api_apps

from .schemas import AppSummary, CreateApp, CreateKey, IssuedKey, RegisterUser, UpdateApp, UserStatus

router = APIRouter(prefix="/api-apps", tags=["应用管理"])
Database = Annotated[AsyncSession, Depends(get_db)]
Identifier = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]


async def owned_app(app_id: Identifier, current_user: AuthenticatedUser, db: Database) -> ApiApplication:
    return await agent_response(api_apps.owned_app(db, current_user.uid, app_id))


OwnedApp = Annotated[ApiApplication, Depends(owned_app)]


async def _save(operation):
    try:
        return await agent_response(operation)
    except api_apps.AppConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("", response_model=list[AppSummary])
async def overview(current_user: AuthenticatedUser, db: Database, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await api_apps.overview(db, current_user.uid)


@router.post("", status_code=201)
async def create_app(payload: CreateApp, current_user: AuthenticatedUser, db: Database) -> dict[str, str]:
    return {"id": await _save(api_apps.create_app(db, current_user.uid, **payload.model_dump()))}


@router.patch("/{app_id}", status_code=204)
async def update_app(payload: UpdateApp, app: OwnedApp, db: Database):
    if payload.name is None and payload.enabled is None:
        raise HTTPException(422, "请选择名称或状态")
    await _save(api_apps.update_app(db, app, payload.name, payload.enabled))


@router.post("/{app_id}/users", status_code=204)
async def register_user(payload: RegisterUser, app: OwnedApp, db: Database):
    await _save(api_apps.register_user(db, app, payload.external_id))


@router.patch("/{app_id}/users/{member_id}", status_code=204)
async def update_user(payload: UserStatus, app: OwnedApp, db: Database, member_id: int = Path(ge=1, le=2147483647)):
    await _save(api_apps.set_user_enabled(db, app, member_id, payload.enabled))


@router.post("/{app_id}/keys", status_code=201, response_model=IssuedKey)
async def create_key(payload: CreateKey, app: OwnedApp, db: Database, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await _save(api_apps.issue_key(db, app, payload.name, days=payload.days))


@router.post("/{app_id}/keys/{key_id}/rotate", status_code=201, response_model=IssuedKey)
async def rotate_key(key_id: Identifier, app: OwnedApp, db: Database, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await _save(api_apps.issue_key(db, app, "", replace_id=key_id))


@router.delete("/{app_id}/keys/{key_id}", status_code=204)
async def revoke_key(key_id: Identifier, app: OwnedApp, db: Database):
    await _save(api_apps.revoke_key(db, app, key_id))
