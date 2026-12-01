"""模型管理 HTTP 请求与响应 Schema。"""

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from src.model.utils import resolve_provider_api_key

T = TypeVar("T")


class ModelProvider(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: str = ""
    name: str = ""
    protocol: str = "openai_compatible"
    base_url: str = ""
    embedding_base_url: str = Field(default="", description="Embedding 完整请求地址，原样使用")
    rerank_base_url: str = Field(default="", description="Rerank 完整请求地址，原样使用")
    api_key: str | None = Field(default=None, exclude=True)
    api_key_env: str = ""
    is_enabled: bool = Field(default=False, strict=True)
    has_api_key: bool = False
    models: list[dict[str, Any]] = Field(default_factory=list)


class ModelProviderResponse(ModelProvider):
    """从供应商记录读取公开字段，保持请求实体的输入行为。"""

    model_config = ConfigDict(from_attributes=True)

    has_api_key: bool = Field(
        default_factory=lambda data: bool(resolve_provider_api_key(data["api_key"], data["api_key_env"]))
    )
    models: Any = Field(default_factory=list, validation_alias="enabled_models")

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


class ModelApiResponse(BaseModel, Generic[T]):
    status: Literal["success"] = "success"
    data: T


__all__ = [
    "ModelApiResponse",
    "ModelCatalogItem",
    "ModelProvider",
    "ModelProviderResponse",
    "ProviderModelCatalog",
]
