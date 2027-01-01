from typing import Any

from pydantic import BaseModel

from backend.services.extension_service.tools.repository import ToolMetadata, get_registered_tools, get_tool_metadata


class ToolArgumentItem(BaseModel):
    name: str
    type: str
    description: str
    required: bool


class ToolCatalogItem(BaseModel):
    slug: str
    name: str
    description: str
    metadata: dict[str, Any]
    args: list[ToolArgumentItem]
    category: str
    tags: list[str]
    icon: str
    config_guide: str


class ToolOptionItem(BaseModel):
    label: str
    value: str


def _load_builtin_tools() -> None:
    """导入静态工具模块，触发扩展 ``@tool`` 的注册逻辑。"""

    from .builtin import ask_user, calculator, call_image_mcp, collaboration, image, knowledge, memory, mysql, ocr_parse_file, present_artifacts, skill_tools, thread_messages, web

    _ = ask_user, calculator, call_image_mcp, collaboration, image, knowledge, memory, mysql, ocr_parse_file, present_artifacts, skill_tools, thread_messages, web


def _argument_type(schema: dict[str, Any]) -> str:
    direct_type = schema.get("type")
    if isinstance(direct_type, str):
        return direct_type
    variants = schema.get("anyOf")
    if isinstance(variants, list):
        types = [item.get("type") for item in variants if isinstance(item, dict)]
        return " | ".join(value for value in types if isinstance(value, str))
    return ""


def _tool_arguments(tool_obj) -> list[ToolArgumentItem]:
    schema_model = tool_obj.tool_call_schema
    schema = schema_model.model_json_schema() if schema_model is not None else {}
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    return [
        ToolArgumentItem(
            name=name,
            type=_argument_type(details),
            description=str(details.get("description") or ""),
            required=name in required,
        )
        for name, details in properties.items()
        if isinstance(details, dict)
    ]


def list_tools(category: str | None = None) -> list[ToolCatalogItem]:
    _load_builtin_tools()
    items: list[ToolCatalogItem] = []
    for tool_obj in get_registered_tools():
        extra = get_tool_metadata(tool_obj.name) or ToolMetadata()
        tool_category = extra.category or "builtin"
        if category is not None and tool_category != category:
            continue
        items.append(
            ToolCatalogItem(
                slug=tool_obj.name,
                name=extra.display_name or tool_obj.name,
                description=tool_obj.description,
                # 保留响应字段，但运行时 metadata 可能包含凭据，不参与目录展示。
                metadata={},
                args=_tool_arguments(tool_obj),
                category=tool_category,
                tags=extra.tags,
                icon=extra.icon,
                config_guide=extra.config_guide,
            )
        )
    return items


def list_tool_options() -> list[ToolOptionItem]:
    return [ToolOptionItem(label=item.name, value=item.slug) for item in list_tools()]
