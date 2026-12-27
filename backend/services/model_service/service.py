"""平台模型管理、预置补齐、目录缓存、模型发现、连通性探测与统一查库校验。"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Any

import httpx
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.models import ModelProvider
from backend.infrastructure.observability import logger
from backend.infrastructure.storage import get_async_redis_client

from .image_models import IMAGE_MODELS
from .presets import MODEL_PROVIDER_PRESETS, get_builtin_api_key_env
from .repository import ModelProviderRepository
from .utils import resolve_provider_api_key

MODEL_CATALOG_CACHE_KEY = "model:catalog:v1"
MODEL_LIST_CACHE_TTL_SECONDS = 3600

SUPPORTED_CHAT_CAPABILITIES: tuple[str, ...] = (
    "chat",
    "vision",
    "reasoning",
    "tools",
    "code",
    "audio",
    "video",
)
_SUPPORTED_CHAT_CAPABILITY_SET: frozenset[str] = frozenset(SUPPORTED_CHAT_CAPABILITIES)
_CAPABILITY_ALIASES: dict[str, str] = {
    "tool": "tools",
    "tool_use": "tools",
    "tool-use": "tools",
    "tool_calling": "tools",
    "tool-calling": "tools",
    "function_calling": "tools",
    "function-calling": "tools",
    "functions": "tools",
    "thinking": "reasoning",
    "extended_thinking": "reasoning",
    "extended-thinking": "reasoning",
}


def _normalize_capabilities(raw: Any) -> list[str]:
    """将上游或配置中的能力声明归一化并过滤到受支持的聊天能力集合。"""
    if isinstance(raw, dict):
        items = [key for key, enabled in raw.items() if enabled is True]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return []

    matched: set[str] = set()
    for value in items:
        if not isinstance(value, str):
            continue
        key = value.strip().lower()
        canonical = _CAPABILITY_ALIASES.get(key, key)
        if canonical in _SUPPORTED_CHAT_CAPABILITY_SET:
            matched.add(canonical)
    return [capability for capability in SUPPORTED_CHAT_CAPABILITIES if capability in matched]


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    """查库校验后的脱敏模型信息（不含明文凭据）。"""

    model_ref: str
    provider_id: str
    display_name: str
    model_id: str
    protocol: str
    category: str
    capabilities: tuple[str, ...] = ()


class ModelConnectionError(RuntimeError):
    """只暴露错误类别与状态码，避免上游响应或 URL 泄露凭据。"""

    def __init__(self, code: str, status_code: int | None = None):
        self.code = code
        self.status_code = status_code
        super().__init__(code)


class ModelProviderConflictError(ValueError):
    """模型供应商标识已存在。"""


async def get_enabled_model(
    db: AsyncSession,
    model_ref: str | None,
    *,
    category: str,
) -> ResolvedModel:
    """业务层单一查库校验入口：确认模型已启用、属于目标分类并返回脱敏信息。"""
    if not isinstance(model_ref, str) or not model_ref:
        raise ValueError("未指定模型")
    provider, model = await ModelProviderRepository(db).get_model_config_by_spec(
        model_ref, category=category
    )
    return ResolvedModel(
        model_ref=f"{provider.provider_id}:{model['model_id']}",
        provider_id=str(provider.provider_id),
        display_name=str(provider.name),
        model_id=str(model["model_id"]),
        protocol=provider.protocol,
        category=model.get("category", "chat"),
        capabilities=tuple(model.get("capabilities") or ()),
    )


def _filter_catalog(
    catalog: dict[str, dict[str, Any]],
    category: str,
) -> dict[str, dict[str, Any]]:
    filtered: dict[str, dict[str, Any]] = {}
    for provider_id, entry in catalog.items():
        models = [
            {
                "model_id": item["model_id"],
                "category": item["category"],
                "capabilities": _normalize_capabilities(item["capabilities"]),
            }
            for item in entry["models"]
            if item["category"] == category
        ]
        if models:
            filtered[provider_id] = {
                "provider_id": entry["provider_id"],
                "display_name": entry["display_name"],
                "models": models,
            }
    # 新对话选择聊天目录的第一项。仅调整返回副本，保留用户的其他选项和原缓存。
    if category == "chat" and config.default_chat_model:
        provider, _, model_id = config.default_chat_model.partition(":")
        if provider in filtered:
            candidates = filtered[provider]["models"]
            for index, item in enumerate(candidates):
                if item["model_id"] == model_id:
                    candidates.insert(0, candidates.pop(index))
                    return {provider: filtered.pop(provider), **filtered}
    return filtered


def _is_valid_catalog(parsed: Any) -> bool:
    if not isinstance(parsed, dict):
        return False
    for provider_id, entry in parsed.items():
        if (
            not isinstance(provider_id, str)
            or not isinstance(entry, dict)
            or entry.get("provider_id") != provider_id
            or not isinstance(entry.get("display_name"), str)
            or not isinstance(entry.get("models"), list)
        ):
            return False
        for item in entry["models"]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("model_id"), str)
                or not item["model_id"]
                or item.get("category") not in {"chat", "embedding", "rerank", "image"}
                or not isinstance(item.get("capabilities"), list)
            ):
                return False
    return True


async def build_model_catalog(
    db: AsyncSession,
    *,
    category: str | None = None,
) -> dict[str, dict[str, Any]]:
    """从 PostgreSQL 构建按厂商分组的已启用脱敏模型目录。"""
    catalog: dict[str, dict[str, Any]] = {}
    for provider in await ModelProviderRepository(db).list_model_providers(enabled_only=True):
        models: list[dict[str, Any]] = []
        for model in provider.enabled_models or []:
            if not isinstance(model, dict):
                continue
            model_id = model.get("model_id")
            item_category = model.get("category", "chat")
            if not isinstance(model_id, str) or not model_id:
                continue
            if category is not None and item_category != category:
                continue
            models.append(
                {
                    "model_id": model_id,
                    "category": item_category,
                    "capabilities": _normalize_capabilities(model.get("capabilities")),
                }
            )
        if models:
            catalog[str(provider.provider_id)] = {
                "provider_id": str(provider.provider_id),
                "display_name": str(provider.name),
                "models": models,
            }
    return catalog


async def _write_model_list_cache(catalog: dict[str, Any]) -> None:
    redis = await get_async_redis_client()
    await redis.set(
        MODEL_CATALOG_CACHE_KEY,
        json.dumps(catalog, ensure_ascii=False),
        ex=MODEL_LIST_CACHE_TTL_SECONDS,
    )


async def list_models(
    db: AsyncSession,
    *,
    category: str = "chat",
) -> dict[str, dict[str, Any]]:
    """读取全量已启用模型目录（按 category 过滤）；缓存失效或不可用时回源 PostgreSQL。"""
    try:
        redis = await get_async_redis_client()
        cached = await redis.get(MODEL_CATALOG_CACHE_KEY)
        if cached is not None:
            try:
                raw = cached.decode() if isinstance(cached, (bytes, bytearray)) else cached
                parsed = json.loads(raw)
                if _is_valid_catalog(parsed):
                    return _filter_catalog(parsed, category)
                logger.warning("模型目录缓存结构无效，已回源 PostgreSQL")
            except (ValueError, UnicodeDecodeError):
                logger.warning("模型目录缓存结构无效，已回源 PostgreSQL")
    except (RedisError, OSError, ValueError) as exc:
        logger.warning("模型目录 Redis 读取失败，已回源 PostgreSQL：%s", exc)

    catalog = await build_model_catalog(db)
    try:
        await _write_model_list_cache(catalog)
    except (RedisError, OSError, ValueError) as exc:
        logger.warning("模型目录 Redis 回填失败：%s", exc)
    return _filter_catalog(catalog, category)


async def refresh_model_list_cache(
    db: AsyncSession,
    *,
    raise_on_database_error: bool = False,
) -> bool:
    """从已提交数据重建全量已启用模型目录缓存。"""
    try:
        catalog = await build_model_catalog(db)
        redis = await get_async_redis_client()
        await redis.delete(MODEL_CATALOG_CACHE_KEY)
        await _write_model_list_cache(catalog)
    except (SQLAlchemyError, ValueError) as exc:
        if raise_on_database_error:
            raise
        logger.warning("模型目录缓存重建失败：%s", exc)
        return False
    except (RedisError, OSError) as exc:
        logger.warning("模型目录 Redis 刷新失败：%s", exc)
        return False
    return True


async def ensure_builtin_model_providers(db: AsyncSession) -> None:
    """启动时幂等补齐缺失的内置模型供应商预置行，不覆盖既有配置。"""
    repository = ModelProviderRepository(db)
    try:
        existing_ids = {
            provider.provider_id for provider in await repository.list_model_providers()
        }
        missing = [
            preset for preset in MODEL_PROVIDER_PRESETS if preset.provider_id not in existing_ids
        ]
        if missing:
            for preset in missing:
                await repository.create_model_provider(
                    provider_id=preset.provider_id,
                    name=preset.name.strip(),
                    base_url=preset.base_url.rstrip("/"),
                    embedding_base_url=preset.embedding_base_url,
                    rerank_base_url=preset.rerank_base_url,
                    protocol=preset.protocol,
                    api_key=preset.api_key,
                    api_key_env=preset.api_key_env,
                    extra_headers={},
                    is_enabled=preset.is_enabled,
                    enabled_models=[
                        {
                            "model_id": model.model_id,
                            "category": model.category,
                            "capabilities": list(model.capabilities),
                        }
                        for model in preset.enabled_models
                    ],
                )
            await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        raise RuntimeError("补齐模型供应商失败") from None


async def get_model_provider(
    db: AsyncSession,
    provider_id: str,
) -> ModelProvider:
    provider = await ModelProviderRepository(db).get_model_provider_by_id(provider_id)
    if provider is None:
        raise LookupError("模型供应商不存在")
    return provider


async def list_model_providers(db: AsyncSession) -> list[ModelProvider]:
    return await ModelProviderRepository(db).list_model_providers()


async def create_model_provider(
    db: AsyncSession,
    *,
    provider_id: str,
    name: str,
    base_url: str,
    protocol: str = "openai_compatible",
    embedding_base_url: str = "",
    rerank_base_url: str = "",
    is_enabled: bool = False,
    models: Sequence[dict[str, Any]] = (),
    api_key: str = "",
) -> dict[str, Any]:
    """创建平台模型供应商配置并刷新全局目录缓存。"""
    if not isinstance(is_enabled, bool):
        raise ValueError("is_enabled 必须是布尔值")
    if any(preset.provider_id == provider_id for preset in MODEL_PROVIDER_PRESETS):
        raise ModelProviderConflictError("内置供应商标识不可用于创建自定义供应商")
    record = {
        "provider_id": provider_id,
        "name": name,
        "protocol": protocol,
        "base_url": base_url,
        "embedding_base_url": embedding_base_url,
        "rerank_base_url": rerank_base_url,
        "api_key": api_key,
        "api_key_env": "",
        "extra_headers": {},
        "is_enabled": is_enabled,
        "enabled_models": models,
    }
    try:
        await ModelProviderRepository(db).create_model_provider(**record)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise ModelProviderConflictError("模型供应商已存在") from None
    except SQLAlchemyError:
        await db.rollback()
        raise RuntimeError("保存模型供应商失败") from None
    return {
        "provider_id": provider_id,
        "cache_refreshed": await refresh_model_list_cache(db),
    }


async def _request_json(
    base_url: str,
    headers: dict[str, str],
    path: str,
    *,
    body: dict[str, Any] | None = None,
) -> Any:
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, trust_env=False) as client:
            response = await client.request(
                "GET" if body is None else "POST",
                f"{base_url.rstrip('/')}{path}",
                headers=headers,
                json=body,
            )
            response.raise_for_status()
            return response.json()
    except httpx.TimeoutException:
        raise ModelConnectionError("timeout") from None
    except httpx.HTTPStatusError as exc:
        raise ModelConnectionError("http_error", exc.response.status_code) from None
    except httpx.RequestError:
        raise ModelConnectionError("connection_error") from None
    except ValueError:
        raise ModelConnectionError("invalid_response") from None
    except (OSError, TimeoutError):
        raise ModelConnectionError("connection_error") from None


def _explicit_non_chat(item: dict[str, Any]) -> bool:
    non_chat = {"embedding", "embeddings", "rerank", "reranking", "image-generation", "text-to-speech", "speech-to-text"}
    for field in ("type", "task"):
        if isinstance(item.get(field), str) and item[field].lower() in non_chat:
            return True
    capabilities = item.get("capabilities")
    if isinstance(capabilities, dict):
        return capabilities.get("chat") is False
    if isinstance(capabilities, list):
        labels = {value.lower() for value in capabilities if isinstance(value, str)}
        return bool(labels & non_chat) and not labels & {"chat", "text-generation"}
    return False


def _validate_url_change_credentials(
    provider: ModelProvider, *, api_key: str | None, api_key_provided: bool,
) -> None:
    """地址变化时显式确认凭据，清空明文不能自动转发内置配置中的密钥。"""
    env_name = get_builtin_api_key_env(provider.provider_id)
    if not resolve_provider_api_key(provider.api_key, env_name):
        return
    if not api_key_provided or (not api_key and resolve_provider_api_key("", env_name)):
        raise ValueError("更改服务地址后必须重新提供 API Key")


async def _resolve_remote_config(
    db: AsyncSession,
    provider_id: str,
    *,
    base_url: str,
    api_key: str | None = None,
    api_key_provided: bool = False,
    protocol: str | None = None,
) -> dict[str, Any]:
    provider = await ModelProviderRepository(db).get_model_provider_by_id(provider_id)
    if provider is None:
        raise LookupError("模型供应商不存在")
    resolved_protocol = protocol if protocol is not None else provider.protocol

    extra_headers = dict(getattr(provider, "extra_headers", None) or {})
    if base_url != provider.base_url:
        _validate_url_change_credentials(provider, api_key=api_key, api_key_provided=api_key_provided)
        extra_headers = {}

    return {
        "protocol": resolved_protocol,
        "base_url": base_url,
        "extra_headers": extra_headers,
        "api_key": api_key if api_key_provided else provider.api_key,
        "api_key_env": get_builtin_api_key_env(provider.provider_id),
    }


async def update_model_provider(
    db: AsyncSession,
    provider_id: str,
    *,
    base_url: str,
    embedding_base_url: str = "",
    rerank_base_url: str = "",
    is_enabled: bool = False,
    models: Sequence[dict[str, Any]] = (),
    api_key: str | None = None,
    api_key_provided: bool = False,
    name: str | None = None,
    protocol: str | None = None,
) -> dict[str, Any]:
    """更新平台模型供应商配置并刷新全局目录缓存。"""
    provider = await ModelProviderRepository(db).get_model_provider_by_id(provider_id)
    if provider is None:
        raise LookupError("模型供应商不存在")
    if not isinstance(is_enabled, bool):
        raise ValueError("is_enabled 必须是布尔值")
    resolved_name = name if name is not None else provider.name
    resolved_protocol = protocol if protocol is not None else provider.protocol

    urls_changed = (
        base_url != provider.base_url
        or embedding_base_url != (getattr(provider, "embedding_base_url", "") or "")
        or rerank_base_url != (getattr(provider, "rerank_base_url", "") or "")
    )
    extra_headers = dict(getattr(provider, "extra_headers", None) or {})
    if urls_changed:
        _validate_url_change_credentials(provider, api_key=api_key, api_key_provided=api_key_provided)
        extra_headers = {}

    update_fields: dict[str, Any] = {
        "name": resolved_name,
        "protocol": resolved_protocol,
        "base_url": base_url,
        "embedding_base_url": embedding_base_url,
        "rerank_base_url": rerank_base_url,
        "extra_headers": extra_headers,
        "is_enabled": is_enabled,
        "enabled_models": models,
        "api_key_env": get_builtin_api_key_env(provider.provider_id),
    }
    if api_key_provided:
        update_fields["api_key"] = api_key
    try:
        updated = await ModelProviderRepository(db).update_model_provider(provider_id, **update_fields)
        if updated is None:
            raise LookupError("模型供应商不存在")
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        raise RuntimeError("更新模型供应商失败") from None
    return {
        "provider_id": provider_id,
        "cache_refreshed": await refresh_model_list_cache(db),
    }


async def delete_model_provider(db: AsyncSession, provider_id: str) -> dict[str, Any]:
    """删除平台模型供应商并刷新全局目录缓存。"""
    try:
        deleted = await ModelProviderRepository(db).delete_model_provider(provider_id)
        if not deleted:
            raise LookupError("模型供应商不存在")
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        raise RuntimeError("删除模型供应商失败") from None
    return {
        "provider_id": provider_id,
        "cache_refreshed": await refresh_model_list_cache(db),
    }


async def discover_provider_models(
    db: AsyncSession,
    provider_id: str,
    *,
    base_url: str,
    api_key: str | None = None,
    api_key_provided: bool = False,
    protocol: str | None = None,
) -> list[dict[str, Any]]:
    remote = await _resolve_remote_config(
        db,
        provider_id,
        base_url=base_url,
        api_key=api_key,
        api_key_provided=api_key_provided,
        protocol=protocol,
    )
    # 部分供应商的聊天模型目录也列出图片型号，防止误选为对话模型。
    discovered = await _discover_config_models(remote)
    return [item for item in discovered if item["model_id"] not in IMAGE_MODELS.get(provider_id, ())]


async def _discover_config_models(config: dict[str, Any]) -> list[dict[str, Any]]:
    headers = dict(config["extra_headers"])
    key = resolve_provider_api_key(config["api_key"], config["api_key_env"])
    protocol = config["protocol"]
    base_url = config["base_url"]
    if protocol == "anthropic":
        if key:
            headers["x-api-key"] = key
        headers.setdefault("anthropic-version", "2023-06-01")
        path = "/models" if base_url.endswith("/v1") else "/v1/models"
        payload = await _request_json(base_url, headers, path)
        raw_items = payload.get("data") if isinstance(payload, dict) else None
    elif protocol == "gemini":
        if key:
            headers["x-goog-api-key"] = key
        path = "/models" if base_url.endswith("/v1beta") else "/v1beta/models"
        payload = await _request_json(base_url, headers, path)
        raw_items = payload.get("models") if isinstance(payload, dict) else None
    else:
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = await _request_json(base_url, headers, "/models")
        raw_items = payload.get("data") if isinstance(payload, dict) else None

    if not isinstance(raw_items, list):
        raise ModelConnectionError("invalid_response")

    models: dict[str, dict[str, Any]] = {}
    for item in raw_items:
        if not isinstance(item, dict):
            raise ModelConnectionError("invalid_response")
        if protocol == "gemini":
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or not raw_name:
                raise ModelConnectionError("invalid_response")
            model_id = raw_name.removeprefix("models/")
            methods = item.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            capabilities: list[str] = ["chat"]
        else:
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id:
                raise ModelConnectionError("invalid_response")
            if _explicit_non_chat(item):
                continue
            capabilities = _normalize_capabilities(item.get("capabilities"))

        models[model_id] = {
            "model_id": model_id,
            "category": "chat",
            "capabilities": capabilities,
        }
    return [models[key] for key in sorted(models)]


async def test_provider_connection(
    db: AsyncSession,
    provider_id: str,
    *,
    base_url: str,
    api_key: str | None = None,
    api_key_provided: bool = False,
    protocol: str | None = None,
) -> dict[str, Any]:
    config = await _resolve_remote_config(
        db,
        provider_id,
        base_url=base_url,
        api_key=api_key,
        api_key_provided=api_key_provided,
        protocol=protocol,
    )
    started = perf_counter()
    try:
        await _discover_config_models(config)
    except ModelConnectionError as exc:
        return {
            "success": False,
            "elapsed_ms": (perf_counter() - started) * 1000,
            "error": exc.code,
            "status_code": exc.status_code,
        }
    return {
        "success": True,
        "elapsed_ms": (perf_counter() - started) * 1000,
        "error": None,
        "status_code": None,
    }
