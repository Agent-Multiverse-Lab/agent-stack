"""模型目录和供应商设置的 HTTP 请求与响应。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from backend.configs import config
from backend.services.model_service.image_models import trusted_image_model
from backend.services.model_service.presets import get_builtin_api_key_env
from backend.services.model_service.utils import resolve_provider_api_key


class ModelProvider(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = ""
    name: str = ""
    protocol: str = "openai_compatible"
    base_url: str = ""
    embedding_base_url: str = Field(default="", description="Embedding 完整请求地址，原样使用")
    rerank_base_url: str = Field(default="", description="Rerank 完整请求地址，原样使用")
    api_key: str | None = Field(default=None, exclude=True)
    is_enabled: bool = Field(default=False, strict=True)
    has_api_key: bool = False
    models: list[dict[str, Any]] = Field(default_factory=list)


class ModelProviderResponse(ModelProvider):
    """从供应商记录读取公开字段，保持请求实体的输入行为。"""

    model_config = ConfigDict(from_attributes=True)

    has_api_key: bool = Field(
        default_factory=lambda data: bool(resolve_provider_api_key(
            data["api_key"], get_builtin_api_key_env(data["provider_id"]),
        ))
    )
    models: Any = Field(default_factory=list, validation_alias="enabled_models")
    image_model_option: str | None = Field(
        default_factory=lambda data: trusted_image_model(
            data["provider_id"], data["base_url"], data["protocol"], config.image_model,
        ),
        exclude_if=lambda value: value is None,
        description="部署允许选用的图片模型，是否已启用仍由 models 和 is_enabled 决定",
    )

    @computed_field
    @property
    def api_key_env(self) -> str:
        """只读返回预置配置名，不采用数据库中的可编辑历史值。"""
        return get_builtin_api_key_env(self.provider_id)

    @field_serializer("models")
    def serialize_models(self, value: Any) -> list[dict[str, Any]]:
        return [
            {
                "model_id": item["model_id"],
                "category": item.get("category", "chat"),
                "capabilities": list(item.get("capabilities") or []),
            }
            for item in (value or [])
            if isinstance(item, dict) and isinstance(item.get("model_id"), str)
        ]


class ModelCatalogItem(BaseModel):
    model_id: str
    category: str
    capabilities: list[str] = Field(default_factory=list)


class ProviderModelCatalog(BaseModel):
    provider_id: str
    display_name: str
    models: list[ModelCatalogItem] = Field(default_factory=list)


class ModelApiResponse[T](BaseModel):
    status: Literal["success"] = "success"
    data: T
