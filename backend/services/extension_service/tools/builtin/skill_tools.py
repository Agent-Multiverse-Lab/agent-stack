"""受信运行上下文提供身份，模型只提交工作区来源或改进原因。"""

from langchain.tools import ToolRuntime
from langchain_core.tools import ToolException
from sqlalchemy.exc import SQLAlchemyError

from backend.infrastructure.database import session_context
from backend.services.agent_service.base_context import BaseContext
from backend.services.extension_service.tools.registry import register


async def _record(runtime: ToolRuntime, action: str, **arguments) -> dict:
    from backend.services.agent_service.execution.skill_receipts import record_skill_tool

    try:
        async with session_context() as db:
            result = await record_skill_tool(db, runtime, action, arguments)
        return result
    except (ValueError, LookupError) as exc:
        raise ToolException(f"错误：{exc}") from exc
    except (SQLAlchemyError, RuntimeError) as exc:
        raise ToolException("错误：数据库未确认保存，请勿声明操作成功") from exc


@register(category="builtin", tags=["skill"], display_name="安装技能")
async def install_skill(source: str, runtime: ToolRuntime[BaseContext], skill_names: list[str] | None = None) -> dict:
    """用户要求安装技能时，将当前 /workspace 下单个 .md 或 .zip 包提交给本人审核。

    source 是工作区绝对路径，skill_names 可指定此包唯一的技能名。不接受外部下载。
    awaiting_user_confirmation 仅表示生成待审草稿。提示用户在工具卡片中查看并确认，切勿声称已经安装。
    """
    source = source.strip()
    if not source or len(source) > 1024 or (skill_names and (len(skill_names) != 1 or len(skill_names[0]) > 64)):
        raise ToolException("错误：请选择一个工作区技能包和至多一个技能名")
    return await _record(runtime, "install_skill", source=source, skill_names=skill_names or [])


@register(category="builtin", tags=["反馈"], display_name="记录改进线索")
async def mark_for_improvement(reason: str, runtime: ToolRuntime[BaseContext]) -> dict:
    """记录用户纠正、工具失败、能力缺口或有依据的可复用经验，记录后继续原任务。

    reason 写明事实、已尝试的处理和当前结果，去除首尾空白后 1 至 4000 字符。
    不含凭据和无关原文。同一问题不重复记录。只有 saved 为真才表示已保存线索，不代表问题已解决或技能已修改。
    """
    reason = reason.strip()
    if not reason or len(reason) > 4000 or "\0" in reason:
        raise ToolException("错误：改进原因应为 1 至 4000 个有效字符")
    return await _record(runtime, "mark_for_improvement", reason=reason)


SKILL_TOOLS = (install_skill, mark_for_improvement)
for _tool in SKILL_TOOLS:
    _tool.handle_tool_error = True
