from typing import Annotated

from backend.services.extension_service.tools.registry import register


@register(category="builtin", tags=["计算"], display_name="计算器")
def calculator(a: Annotated[int, "计算元素a"], b: Annotated[int, "计算元素b"]):
    """计算专用的计算器，当用户有计算需求请调用该工具"""
    return a + b
