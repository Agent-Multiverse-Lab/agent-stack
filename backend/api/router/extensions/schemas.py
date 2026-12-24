"""扩展路由的请求与响应。共享类型沿用 Skill 与工具服务的定义。"""

from pydantic import BaseModel

from backend.extensions.skills.service import SkillDetail, SkillDraft, SkillInstall, SkillPatch, SkillSummary
from backend.extensions.tools.service import ToolArgumentItem, ToolCatalogItem, ToolOptionItem


class ToolCatalogResponse(BaseModel):
    success: bool = True
    data: list[ToolCatalogItem]


class ToolOptionsResponse(BaseModel):
    success: bool = True
    data: list[ToolOptionItem]


__all__ = [
    "SkillDetail",
    "SkillDraft",
    "SkillInstall",
    "SkillPatch",
    "SkillSummary",
    "ToolArgumentItem",
    "ToolCatalogItem",
    "ToolCatalogResponse",
    "ToolOptionItem",
    "ToolOptionsResponse",
]
