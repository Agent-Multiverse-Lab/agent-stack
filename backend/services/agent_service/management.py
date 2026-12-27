"""Agent 详情配置查询。"""

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import User
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin import AGENT_CLASSES
from backend.services.agent_service.repositories import AgentRepository
from backend.services.agent_service.schemas import AgentContext
from backend.services.extension_service.mcp.service import list_mcp_servers
from backend.services.extension_service.skills.service import SkillService
from backend.services.extension_service.tools.builtin.mysql import mysql_tools_for
from backend.services.model_service.service import get_enabled_model


async def get_agent_context(db: AsyncSession, agent_id: str, user: User) -> AgentContext | None:
    """用数据库配置覆盖 BaseContext 默认值，返回详情所需的配置字段。"""
    record = await AgentRepository(db).get_by_slug(agent_id)
    if record is None:
        return None
    stored = record.agent_config or {}
    defaults = BaseContext()
    values = {
        key: stored.get(key, getattr(defaults, key))
        for key in AgentContext.model_fields
        if key not in {"model", "provider_id", "skill_root", "skills"}
    }
    # 直接读取执行图使用的工具定义，查询详情无需加载模型或连接 MCP。
    # 旧配置关联的执行图可能已经下线，仍允许读取配置及 Skill 授权。
    agent_class = AGENT_CLASSES.get(record.backend_id)
    if agent_class is not None:
        tools = list(values["tools"] or [])
        for tool in (*agent_class.builtin_tools, *mysql_tools_for(str(user.uid))):
            if tool.name not in tools:
                tools.append(tool.name)
        values["tools"] = tools
    model_spec = stored.get("model_spec")
    values["provider_id"], values["model"] = (
        model_spec.split(":", 1)
        if model_spec
        else (defaults.provider_id, defaults.model)
    )
    skills = await SkillService(db).list_agent_skills(user, record)
    values["skills"] = [skill.slug for skill in skills]
    values["skill_root"] = "/skill"
    return AgentContext(**values)


class AgentConfigConflict(Exception):
    """编辑期间其他管理员已经更新了同一配置项。"""


async def set_agent_model(
    db: AsyncSession, agent_id: str, *, expected: str | None, model_spec: str | None,
) -> None:
    """仅调整协作时选用的角色模型，普通聊天和已有模型快照沿用原来的选择。"""
    agent = await AgentRepository(db).get_by_slug(agent_id, for_update=True)
    if agent is None:
        raise LookupError("Agent 不存在")
    stored = dict(agent.agent_config or {})
    if (stored.get("model_spec") or None) != expected:
        raise AgentConfigConflict("协作模型已更新，请重新加载后再保存")
    if model_spec is None:
        stored.pop("model_spec", None)
    else:
        try:
            model = await get_enabled_model(db, model_spec, category="chat")
        except (LookupError, ValueError) as exc:
            raise ValueError("请选择已启用的聊天模型") from exc
        stored["model_spec"] = model.model_ref
    agent.agent_config = stored
    await db.commit()


async def set_agent_summary(
    db: AsyncSession, agent_id: str, *, expected: dict[str, int | str], summary: dict[str, int | str],
) -> None:
    """仅替换角色的摘要配置。未配置的字段按详情页展示的默认值进行比较。"""
    agent = await AgentRepository(db).get_by_slug(agent_id, for_update=True)
    if agent is None:
        raise LookupError("Agent 不存在")
    stored = agent.agent_config or {}
    defaults = BaseContext()
    fields = ("summary_threshold", "summary_keep_messages", "summary_tool_result_token_limit", "summary_prompt")
    current = {key: stored.get(key, getattr(defaults, key)) for key in fields}
    if current != expected:
        raise AgentConfigConflict("摘要配置已更新，请重新加载后再保存")
    agent.agent_config = {**stored, **{key: summary[key] for key in fields}}
    await db.commit()


async def set_agent_prompt(db: AsyncSession, agent_id: str, *, expected: str, prompt: str) -> None:
    """只覆盖指定角色的自定义提示词，已有会话的配置快照保持不变。"""
    agent = await AgentRepository(db).get_by_slug(agent_id, for_update=True)
    if agent is None:
        raise LookupError("Agent 不存在")
    stored = agent.agent_config or {}
    if stored.get("system_prompt", "") != expected:
        raise AgentConfigConflict("系统提示词已更新，请重新加载后再保存")
    agent.agent_config = {**stored, "system_prompt": prompt}
    await db.commit()


async def set_agent_mcps(db: AsyncSession, agent_id: str, servers: list[str] | None) -> list[str]:
    """仅显式选择全部时写入空列表，保持运行时及历史会话的配置语义。"""
    if servers is not None:
        available = set(list_mcp_servers())
        if not servers or len(set(servers)) != len(servers) or any(
            not name.strip() or name != name.strip() or name not in available for name in servers
        ):
            raise ValueError("请选择已启用的 MCP 服务，或明确选择全部服务")
    agent = await AgentRepository(db).get_by_slug(agent_id, for_update=True)
    if agent is None:
        raise LookupError("Agent 不存在")
    selected = servers or []
    agent.agent_config = {**(agent.agent_config or {}), "mcps": selected}
    await db.commit()
    return selected


async def update_agent(db: AsyncSession, agent_id: str, fields: dict):
    """校验部分更新语义并保存数据库 Agent。"""
    if not fields:
        raise ValueError("至少提供一个需要更新的字段")
    if any(value is None for value in fields.values()):
        raise ValueError("更新字段不能为 null")

    agent = await AgentRepository(db).update_agent(agent_id, **fields)
    if agent is None:
        raise LookupError("Agent 不存在")
    await db.commit()
    await db.refresh(agent)
    return agent
