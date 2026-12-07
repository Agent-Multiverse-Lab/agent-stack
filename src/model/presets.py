"""平台预置模型供应商常量，覆盖 OpenAI / Anthropic / Gemini / DeepSeek / DashScope。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class PresetModel:
    model_id: str
    category: str = "chat"
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelProviderPreset:
    provider_id: str
    name: str
    base_url: str
    embedding_base_url: str = ""
    rerank_base_url: str = ""
    enabled_models: tuple[PresetModel, ...]
    api_key: str = ""
    api_key_env: str = ""
    protocol: str = "openai_compatible"
    is_enabled: bool = False


MODEL_PROVIDER_PRESETS: tuple[ModelProviderPreset, ...] = (
    # https://api-docs.deepseek.com/quick_start/pricing/
    ModelProviderPreset(
        provider_id="deepseek",
        name="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        protocol="openai_compatible",
        enabled_models=(
            PresetModel(model_id="deepseek-v4-pro", category="chat"),
            PresetModel(model_id="deepseek-flash", category="chat"),
        ),
    ),
    # https://help.aliyun.com/zh/model-studio/models
    ModelProviderPreset(
        provider_id="dashscope",
        name="Qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        rerank_base_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
        api_key_env="DASHSCOPE_API_KEY",
        protocol="openai_compatible",
        enabled_models=(
            PresetModel(model_id="qwen4-max", category="chat"),
            PresetModel(model_id="qwen3.7-plus", category="chat"),
            PresetModel(model_id="qwen3.8-flash", category="chat"),
            PresetModel(model_id="qwen3.8-27b", category="chat"),
            PresetModel(model_id="qwen3.7-text-embedding", category="embedding"),
            PresetModel(model_id="qwen3.7-text-embedding-flash", category="embedding"),
            PresetModel(model_id="text-embedding-v4", category="embedding"),
            PresetModel(model_id="qwen3.7-text-rerank", category="rerank"),
            PresetModel(model_id="qwen3-rerank", category="rerank"),
        ),
    ),
    # https://developers.openai.com/api/docs/models/gpt-5.6-sol
    # GPT-6.2 工具调用要求 Responses API；此处选用支持 Chat Completions 工具调用的 GPT-5.6。
    ModelProviderPreset(
        provider_id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        embedding_base_url="https://api.openai.com/v1/embeddings",
        api_key_env="OPENAI_API_KEY",
        protocol="openai_compatible",
        enabled_models=(
            PresetModel(model_id="gpt-5.6-sol", category="chat"),
            PresetModel(model_id="gpt-5.6-terra", category="chat"),
            PresetModel(model_id="gpt-5.6-luna", category="chat"),
            PresetModel(model_id="text-embedding-3-small", category="embedding"),
            PresetModel(model_id="text-embedding-3-large", category="embedding"),
        ),
    ),
    # https://platform.claude.com/docs/en/models/overview
    ModelProviderPreset(
        provider_id="anthropic",
        name="Anthropic",
        base_url="https://api.anthropic.com",
        api_key_env="ANTHROPIC_API_KEY",
        protocol="anthropic",
        enabled_models=(
            PresetModel(model_id="claude-fable-5-2", category="chat"),
            PresetModel(model_id="claude-opus-5-5", category="chat"),
            PresetModel(model_id="claude-sonnet-5-5", category="chat"),
            PresetModel(model_id="claude-haiku-5-5", category="chat"),
        ),
    ),
    # https://aistudio.google.com/docs/models
    ModelProviderPreset(
        provider_id="gemini",
        name="Gemini",
        base_url="https://generativelanguage.googleapis.com",
        embedding_base_url="https://generativelanguage.googleapis.com/v1beta/openai/embeddings",
        api_key_env="GEMINI_API_KEY",
        protocol="gemini",
        enabled_models=(
            PresetModel(model_id="gemini-4-carbon", category="chat"),
            PresetModel(model_id="gemini-4-neon", category="chat"),
            PresetModel(model_id="gemini-4-hydrogen", category="chat"),
            PresetModel(model_id="gemini-4-argon", category="chat"),
            PresetModel(model_id="gemini-3.5-flash-lite", category="chat"),
            PresetModel(model_id="gemini-embedding-2", category="embedding"),
            PresetModel(model_id="gemini-embedding-001", category="embedding"),
        ),
    ),
)


def get_builtin_api_key_env(provider_id: str) -> str:
    """按内置供应商标识读取固定配置名，自定义供应商不回退到环境配置。"""
    return next(
        (preset.api_key_env for preset in MODEL_PROVIDER_PRESETS if preset.provider_id == provider_id),
        "",
    )


__all__ = [
    "MODEL_PROVIDER_PRESETS",
    "get_builtin_api_key_env",
    "ModelProviderPreset",
    "PresetModel",
]
