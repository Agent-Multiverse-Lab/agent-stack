"""仅登录用户可管理当前密码版本下的本人密钥。"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.identity_service.auth import password_version
from backend.services.identity_service.key_repository import PersonalKeyRepository
from backend.services.identity_service.personal_keys import issue_key

from .auth import AuthRoute
from .schemas import PersonalKeyCreate, PersonalKeyIssued, PersonalKeyScope, PersonalKeyStatus, PersonalKeySummary

router = APIRouter(prefix="/auth/me/api-keys", tags=["personal-api-keys"], route_class=AuthRoute)
Database = Annotated[AsyncSession, Depends(get_db)]


@router.get("", response_model=list[PersonalKeySummary])
async def list_keys(user: AuthenticatedUser, db: Database):
    return await PersonalKeyRepository(db).list_owned(user.uid, password_version(user.password_hash))


@router.post("", response_model=PersonalKeyIssued, status_code=201)
async def create_key(payload: PersonalKeyCreate, user: AuthenticatedUser, db: Database, response: Response):
    try:
        issued = await issue_key(
            db, user, request_id=str(payload.request_id), name=payload.name,
            access_level=payload.access_level, expires_at=payload.expires_at,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if issued is None:
        raise HTTPException(409, "该请求已签发密钥，请刷新列表核对。遗失密钥请撤销后重新创建。")
    response.headers["Cache-Control"] = "no-store"
    key, secret = issued
    return PersonalKeyIssued(api_key=PersonalKeySummary.model_validate(key), secret=secret)


async def owned_key(key_id: Annotated[int, Path(gt=0, le=2147483647)], user: AuthenticatedUser, db: Database):
    key = await PersonalKeyRepository(db).lock_owned(user.uid, password_version(user.password_hash), key_id)
    if key is None:
        raise HTTPException(404, "密钥不存在")
    return key


@router.patch("/{key_id}", response_model=PersonalKeySummary)
async def update_key(payload: PersonalKeyStatus | PersonalKeyScope, db: Database, key=Depends(owned_key)):
    if isinstance(payload, PersonalKeyStatus):
        key.is_enabled = payload.is_enabled
    else:
        key.access_level = payload.access_level
    await db.commit()
    return key


@router.delete("/{key_id}", status_code=204)
async def revoke_key(db: Database, key=Depends(owned_key)):
    key.is_enabled = False
    key.revoked_at = datetime.now(UTC)
    await db.commit()
