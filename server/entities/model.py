"""模型管理 HTTP 请求与响应 Schema。"""

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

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
    is_enabled: bool = Field(default=False, strict=True)
    has_api_key: bool = False
    models: list[dict[str, Any]] = Field(default_factory=list)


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
    "ProviderModelCatalog",
]
