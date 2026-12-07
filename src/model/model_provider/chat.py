"""基于 LangChain 官方三家协议包构造单次 Chat 运行实例。"""

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from sqlalchemy.ext.asyncio import AsyncSession

from ..presets import get_builtin_api_key_env
from ..repository import fetch_model_config
from ..utils import resolve_provider_api_key

# 标准协议名；其他协议标识统一按 OpenAI compatible 处理。
SUPPORTED_CHAT_PROTOCOLS = frozenset({"openai_compatible", "anthropic", "gemini"})


def build_chat_model(
    *,
    protocol: str,
    model_id: str,
    api_key: str,
    base_url: str,
    extra_headers: dict[str, str] | None = None,
) -> BaseChatModel:
    """Anthropic / Gemini 使用专用实现，其余统一使用 OpenAI compatible。"""
    headers = dict(extra_headers or {})
    if protocol == "anthropic":
        return ChatAnthropic(
            model=model_id,
            api_key=api_key,
            base_url=base_url,
            default_headers=headers,
        )
    if protocol == "gemini":
        return ChatGoogleGenerativeAI(
            model=model_id,
            api_key=api_key,
            base_url=base_url,
            additional_headers=headers,
        )
    return ChatOpenAI(
        model=model_id,
        api_key=api_key,
        base_url=base_url,
        default_headers=headers,
    )


async def load_chat_model(
    *,
    provider_id: str,
    model_id: str,
    db: AsyncSession | None = None,
) -> BaseChatModel:
    """按明确的供应商与模型 ID 加载单次执行使用的 ChatModel。"""
    provider, model = await fetch_model_config(
        f"{provider_id}:{model_id}", category="chat", db=db
    )
    return build_chat_model(
        protocol=provider.protocol,
        model_id=model["model_id"],
        api_key=resolve_provider_api_key(provider.api_key, get_builtin_api_key_env(provider.provider_id)),
        base_url=provider.base_url,
        extra_headers=dict(provider.extra_headers or {}),
    )


__all__ = [
    "SUPPORTED_CHAT_PROTOCOLS",
    "build_chat_model",
    "load_chat_model",
]
