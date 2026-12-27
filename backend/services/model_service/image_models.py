"""可由部署选用、通过模型目录显式启用的图片模型。"""

from .presets import MODEL_PROVIDER_PRESETS

IMAGE_MODELS = {
    "dashscope": frozenset({
        "qwen-image-2.0-pro-2026-04-22", "qwen-image-2.0-pro", "qwen-image-2.0",
    }),
    "openai": frozenset({"gpt-image-1", "gpt-image-1.5", "gpt-image-2"}),
}


def trusted_image_model(provider_id: str, base_url: str, protocol: str, model_ref: str) -> str | None:
    """仅将内置供应商原始配置与已实现的模型协议配对。"""
    if not isinstance(model_ref, str):
        return None
    name, _, model = model_ref.partition(":")
    if name != provider_id or model not in IMAGE_MODELS.get(name, ()):
        return None
    preset = next(item for item in MODEL_PROVIDER_PRESETS if item.provider_id == name)
    if base_url.rstrip("/") != preset.base_url or protocol != preset.protocol:
        return None
    return model
