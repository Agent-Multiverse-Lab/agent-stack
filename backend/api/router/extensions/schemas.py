"""扩展路由的请求与响应。共享类型沿用 Skill 与工具服务的定义。"""

from pydantic import BaseModel, ConfigDict, Field

from backend.extensions.skills.service import SkillDetail, SkillDraft, SkillInstall, SkillPatch, SkillSummary
from backend.extensions.skills.tool_receipts import SkillToolReview
from backend.extensions.skills.versions import SkillComparison, SkillHistory, SkillVersionSummary
from backend.extensions.tools.service import ToolArgumentItem, ToolCatalogItem, ToolOptionItem


class SkillVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: str = Field(min_length=1, max_length=32)


class ToolCatalogResponse(BaseModel):
    success: bool = True
    data: list[ToolCatalogItem]


class ToolOptionsResponse(BaseModel):
    success: bool = True
    data: list[ToolOptionItem]


__all__ = [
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
