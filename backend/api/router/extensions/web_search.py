"""管理员设置与单次试用。试用只提交预设的公开查询，不回传上游数据。"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AdminUser
from backend.database import get_db
from backend.extensions.web import providers, settings
from backend.extensions.web.settings import Operation, ProviderId, WebSettings


class WebSettingsRoute(APIRoute):
    """禁止 FastAPI 在 422 中回传含密钥的输入。"""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                response = await handler(request)
            except RequestValidationError:
                raise HTTPException(422, "网页服务配置格式无效") from None
            except providers.ProviderError as exc:
                raise HTTPException(502, str(exc)) from None
            except settings.WebError as exc:
                raise HTTPException(422, str(exc)) from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


class KeyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr


class DefaultUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: ProviderId | None


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: ProviderId
    operation: Operation
    api_key: SecretStr | None = None


router = APIRouter(prefix="/agent/settings/web-search", tags=["agent"], route_class=WebSettingsRoute)


@router.get("")
async def read(current_user: AdminUser, db: AsyncSession = Depends(get_db)) -> WebSettings:
    return await settings.read_settings(db)


@router.put("/keys/{provider}")
async def save_key(
    provider: ProviderId, payload: KeyUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> WebSettings:
    return await settings.save_key(db, provider, payload.api_key)


@router.put("/defaults/{operation}")
async def select_default(
    operation: Operation, payload: DefaultUpdate, current_user: AdminUser, db: AsyncSession = Depends(get_db),
) -> WebSettings:
    return await settings.save_default(db, operation, payload.provider)


@router.post("/test")
async def probe(payload: Probe, current_user: AdminUser, db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    provider, key = await settings.resolve(db, payload.operation, payload.provider, payload.api_key)
    if payload.operation == "search":
        result = await providers.execute(providers.SearchInput(query="Python 官方文档", count=1), provider, key)
        if not result["results"]:
            raise providers.ProviderError("未返回搜索结果")
    else:
        await providers.execute(providers.FetchInput(url="https://docs.python.org/3/tutorial/index.html"), provider, key)
    return {"passed": True}
