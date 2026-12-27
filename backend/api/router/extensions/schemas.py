"""扩展路由的请求与响应。共享类型沿用 Skill 与工具服务的定义。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from backend.services.agent_service.execution.skill_receipts import SkillToolReview
from backend.services.extension_service.mcp.personal import PersonalUpdate, PersonalView, PersonalWrite, Revision, Slug
from backend.services.extension_service.skills.service import SkillDetail, SkillDraft, SkillInstall, SkillPatch, SkillSummary
from backend.services.extension_service.skills.versions import SkillComparison, SkillHistory, SkillVersionSummary
from backend.services.extension_service.tools.service import ToolArgumentItem, ToolCatalogItem, ToolOptionItem
from backend.services.extension_service.web.settings import Operation, ProviderId


class PersonalCatalog(BaseModel):
    endpoints: dict[str, list[str]]
    servers: list[PersonalView]


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: Revision


class ConnectionControl(ConnectionRequest):
    action: Literal["enable", "disable", "disconnect"]


class AuthorizationResult(ConnectionRequest):
    state: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")
    code: SecretStr = Field(min_length=1, max_length=8192)


class AuthorizationStart(BaseModel):
    revision: Revision
    authorization_url: str


class SkillVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: str = Field(min_length=1, max_length=32)


class ToolCatalogResponse(BaseModel):
    success: bool = True
    data: list[ToolCatalogItem]


class ToolOptionsResponse(BaseModel):
    success: bool = True
    data: list[ToolOptionItem]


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


__all__ = [
    "KeyUpdate",
    "DefaultUpdate",
    "Probe",
    "AuthorizationResult",
    "AuthorizationStart",
    "ConnectionControl",
    "ConnectionRequest",
    "PersonalCatalog",
    "PersonalUpdate",
    "PersonalView",
    "PersonalWrite",
    "Revision",
    "Slug",
    "SkillComparison",
    "SkillDetail",
    "SkillDraft",
    "SkillHistory",
    "SkillInstall",
    "SkillPatch",
    "SkillSummary",
    "SkillToolReview",
    "SkillVersionRequest",
    "SkillVersionSummary",
    "ToolArgumentItem",
    "ToolCatalogItem",
    "ToolCatalogResponse",
    "ToolOptionItem",
    "ToolOptionsResponse",
]
