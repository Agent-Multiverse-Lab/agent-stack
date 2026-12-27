"""向主 Agent 提供受账户开关和执行租约约束的记忆工具。"""

import json
from typing import Annotated

from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage

from backend.services.agent_service.memory import remember_memory as update_memory
from backend.services.extension_service.tools.registry import register


@register(
    description="在当前用户明确要求时追加长期记忆，或用 replaces 唯一精确匹配旧文本后纠正。不能选择账户或路径。",
    category="memory",
    tags=["个人记忆"],
    display_name="更新记忆",
    config_guide="在账户设置中启用和管理个人记忆。仅主会话可用。",
)
async def remember_memory(
    content: Annotated[str, "用户明确要求长期记住的内容，最多 4 KiB"],
    runtime: ToolRuntime,
    replaces: Annotated[str | None, "纠正时唯一匹配的原文，最多 4 KiB"] = None,
) -> dict | ToolMessage:
    """用服务器注入的执行身份更新记忆，失败同时投影到流和历史。"""
    try:
        return await update_memory(runtime.context, content, replaces)
    except ValueError as exc:
        return ToolMessage(
            name="remember_memory", tool_call_id=runtime.tool_call_id, status="error",
            content=json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False),
        )
