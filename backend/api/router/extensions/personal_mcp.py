"""个人 MCP 管理与认证。错误不回传请求输入或远端响应。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.extension_service.mcp import personal, personal_oauth, personal_repository, personal_runtime

from .schemas import (
    AuthorizationResult,
    AuthorizationStart,
    ConnectionControl,
    ConnectionRequest,
    PersonalCatalog,
    PersonalUpdate,
    PersonalView,
    PersonalWrite,
    Revision,
    Slug,
)

Database = Annotated[AsyncSession, Depends(get_db)]


class PersonalRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                response = await handler(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except (RequestValidationError, ValueError):
                raise HTTPException(422, "请检查服务地址、请求头、变量和认证方式") from None
            except LookupError:
                raise HTTPException(404, "个人 MCP 不存在") from None
            except (personal_repository.RevisionConflict, IntegrityError):
                raise HTTPException(409, "服务标识已存在或配置已变更，请刷新") from None
            except personal.NeedAuthorization:
                raise HTTPException(403, "授权失效，请重新授权") from None
            except personal.ConnectionFailed:
                raise HTTPException(502, "连接失败，请重试") from None
            except RuntimeError:
                raise HTTPException(503, "个人连接不可用，请检查凭据加密配置") from None

        return handle


router = APIRouter(prefix="/mcp/personal", tags=["mcp"], route_class=PersonalRoute)


@router.get("")
async def catalog(user: AuthenticatedUser, db: Database) -> PersonalCatalog:
    return PersonalCatalog(
        endpoints=personal.approved_endpoints(),
        servers=[personal.view(row) for row in await personal_repository.list_owned(db, str(user.uid))],
    )


@router.post("", status_code=201)
async def create(data: PersonalWrite, user: AuthenticatedUser, db: Database) -> PersonalView:
    return await personal.save(db, str(user.uid), data)


@router.put("/{slug}")
async def update(slug: Slug, data: PersonalUpdate, user: AuthenticatedUser, db: Database) -> PersonalView:
    if slug != data.slug:
        raise HTTPException(422, "服务标识不能修改")
    return await personal.save(db, str(user.uid), data)


@router.delete("/{slug}", status_code=204)
async def delete(slug: Slug, revision: Revision, user: AuthenticatedUser, db: Database) -> None:
    row = await personal_repository.require_owned(db, str(user.uid), slug, revision)
    await db.delete(row)
    await db.flush()


@router.post("/{slug}/control")
async def control(slug: Slug, data: ConnectionControl, user: AuthenticatedUser, db: Database) -> PersonalView:
    return await personal.control(db, str(user.uid), slug, data.revision, data.action)


@router.post("/{slug}/check")
async def check(slug: Slug, data: ConnectionRequest, user: AuthenticatedUser, db: Database) -> PersonalView:
    return await personal_runtime.check(db, str(user.uid), slug, data.revision)


@router.post("/{slug}/authorize", response_model=AuthorizationStart)
async def authorize(slug: Slug, data: ConnectionRequest, user: AuthenticatedUser, db: Database):
    return await personal_oauth.begin(db, str(user.uid), slug, data.revision)


@router.post("/{slug}/complete")
async def complete(slug: Slug, data: AuthorizationResult, user: AuthenticatedUser, db: Database) -> PersonalView:
    return await personal_oauth.complete(db, str(user.uid), slug, data.revision, data.state, data.code.get_secret_value())
