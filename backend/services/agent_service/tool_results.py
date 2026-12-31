"""工具声明和执行结果的存储与展示格式。"""

import json
from typing import Any


def tool_declarations(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """流式模型记录和最终检查点保留相同的声明字段和顺序。"""
    return [{"id": call.get("id"), "name": call.get("name"), "args": call.get("args", {})} for call in calls]


def tool_output_content(output: Any) -> str:
    """从工具的结构化输出还原聊天文本，保留多模态内容块。"""
    value = output.get("content") if isinstance(output, dict) else output
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)
