"""Agent 详情配置查询。"""

from sqlalchemy.ext.asyncio import AsyncSession

from backend.agents.base_context import BaseContext
from backend.api.entities.agent import AgentContext
from backend.database.repositories import AgentRepository


async def get_agent_context(db: AsyncSession, agent_id: str) -> AgentContext | None:
    """用数据库配置覆盖 BaseContext 默认值，返回详情所需的配置字段。"""
    stored = await AgentRepository(db).get_agent_config(agent_id)
    if stored is None:
        return None
    defaults = BaseContext()
    values = {
        key: stored.get(key, getattr(defaults, key))
        for key in AgentContext.model_fields
        if key not in {"model", "provider_id"}
    }
    model_spec = stored.get("model_spec")
    values["provider_id"], values["model"] = (
        model_spec.split(":", 1)
        if model_spec
        else (defaults.provider_id, defaults.model)
    )
    if values["skill_root"] is not None:
        values["skill_root"] = str(values["skill_root"])
    return AgentContext(**values)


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
