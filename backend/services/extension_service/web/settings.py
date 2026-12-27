"""管理端和执行进程每次读取同一份配置，只有执行时才解密选中的密钥。"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, SecretStr
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.credential_types import decrypt_credential, encrypt_credential
from backend.services.extension_service.web.models import WebSearchSettings

Operation = Literal["search", "fetch"]
ProviderId = Literal["tavily", "deepseek", "doubao"]


@dataclass(frozen=True)
class Provider:
    name: str
    environment: str
    search_url: str
    fetch_url: str | None = None


PROVIDERS: dict[ProviderId, Provider] = {
    "tavily": Provider(
        "Tavily", "TAVILY_API_KEY", "https://api.tavily.com/search", "https://api.tavily.com/extract",
    ),
    "deepseek": Provider(
        "DeepSeek", "DEEPSEEK_API_KEY", "https://api.deepseek.com/v1/tools/search",
        "https://api.deepseek.com/v1/tools/fetch",
    ),
    "doubao": Provider(
        "Doubao Custom", "DOUBAO_SEARCH_API_KEY", "https://open.feedcoopapi.com/search_api/web_search",
    ),
}


class WebError(Exception):
    """只包含可安全展示的错误信息。"""


class ProviderState(BaseModel):
    id: ProviderId
    name: str
    environment: str
    supports_fetch: bool
    source: Literal["database", "environment", "none"]


class Selection(BaseModel):
    selected: ProviderId | None
    effective: ProviderId | None


class WebSettings(BaseModel):
    providers: list[ProviderState]
    search: Selection
    fetch: Selection


def _environment(provider: ProviderId) -> str:
    return getattr(config, PROVIDERS[provider].environment.lower()).strip()


def _supports(provider: ProviderId, operation: Operation) -> bool:
    return provider in PROVIDERS and (
        operation == "search" or (operation == "fetch" and PROVIDERS[provider].fetch_url is not None)
    )


async def _read(db: AsyncSession) -> WebSearchSettings:
    statement = select(WebSearchSettings).where(WebSearchSettings.id == 1).execution_options(populate_existing=True)
    return (await db.execute(statement)).scalar_one_or_none() or WebSearchSettings(id=1)


def _describe(row: WebSearchSettings) -> WebSettings:
    states = []
    for provider, spec in PROVIDERS.items():
        stored = getattr(row, f"{provider}_ciphertext") is not None
        source = "database" if stored else "environment" if _environment(provider) else "none"
        states.append(ProviderState(
            id=provider, name=spec.name, environment=spec.environment,
            supports_fetch=spec.fetch_url is not None, source=source,
        ))

    def selection(operation: Operation) -> Selection:
        selected = getattr(row, operation)
        effective = selected or next((
            state.id for state in states if state.source != "none" and _supports(state.id, operation)
        ), None)
        return Selection(selected=selected, effective=effective)

    return WebSettings(providers=states, search=selection("search"), fetch=selection("fetch"))


async def read_settings(db: AsyncSession) -> WebSettings:
    return _describe(await _read(db))


async def _update(db: AsyncSession, field: str, value: str | None) -> WebSettings:
    # 并发修改不同服务或不同默认值时只覆盖目标列。
    values = {field: value}
    statement = insert(WebSearchSettings).values(id=1, **values)
    await db.execute(statement.on_conflict_do_update(index_elements=[WebSearchSettings.id], set_=values))
    return await read_settings(db)


def _validate_key(key: str) -> None:
    if not key or len(key) > 4096 or not key.isascii() or not key.isprintable() or " " in key:
        raise WebError("请检查网页服务的 API Key")


async def save_key(db: AsyncSession, provider: ProviderId, api_key: SecretStr) -> WebSettings:
    key = api_key.get_secret_value().strip()
    ciphertext = None
    if key:
        _validate_key(key)
        try:
            ciphertext = encrypt_credential(key)
        except RuntimeError:
            raise WebError("无法加密网页服务密钥，请检查 MODEL_CREDENTIAL_KEY") from None
    return await _update(db, f"{provider}_ciphertext", ciphertext)


async def save_default(db: AsyncSession, operation: Operation, provider: ProviderId | None) -> WebSettings:
    if provider is not None:
        await resolve(db, operation, provider)
    return await _update(db, operation, provider)


async def resolve(
    db: AsyncSession, operation: Operation, provider: ProviderId | None = None, draft: SecretStr | None = None,
) -> tuple[ProviderId, SecretStr]:
    """显式选择缺少密钥时停止，防止向其他服务泄露查询或消耗其额度。"""
    row = await _read(db)
    if provider is None:
        provider = getattr(_describe(row), operation).effective
    if provider is None or not _supports(provider, operation):
        raise WebError("请先为该操作配置可用的网页服务")
    if draft is not None:
        key = draft.get_secret_value().strip()
    else:
        stored = getattr(row, f"{provider}_ciphertext")
        try:
            key = decrypt_credential(stored) if stored is not None else _environment(provider)
        except RuntimeError:
            raise WebError("无法解密网页服务密钥，请检查 MODEL_CREDENTIAL_KEY") from None
    _validate_key(key)
    return provider, SecretStr(key)
