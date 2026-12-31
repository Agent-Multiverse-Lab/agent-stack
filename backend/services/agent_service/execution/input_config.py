"""会话冻结角色默认值，输入和 Run 各自拥有一份配置。"""

from copy import deepcopy
from dataclasses import fields

from backend.infrastructure.database.models import Agent, AgentRun
from backend.services.agent_service.base_context import BaseContext, validate_agent_config
from backend.services.extension_service.skills.package import SLUG

# 这些值来自本次执行的身份和已解析模型，永远不能从角色配置恢复。
_RUNTIME_FIELDS = {"uid", "thread_id", "parent_thread_id", "run_id", "created_by_run_id", "request_id", "provider_id", "model"}
SESSION_OPTIONS = ("model_spec", "skills", "preload_skills")


def context_values(context: BaseContext) -> dict:
    return {
        item.name: deepcopy(getattr(context, item.name))
        for item in fields(context) if item.init and item.name not in _RUNTIME_FIELDS
    }


def session_config(agent: Agent) -> dict:
    """创建会话时冻结角色和后端默认值。工具审批授权只对当前轮次有效。"""
    from backend.services.agent_service.buildin import AGENT_CLASSES

    backend = AGENT_CLASSES.get(agent.backend_id)
    defaults = context_values(backend.agent_context() if backend else BaseContext())
    stored = validate_agent_config(agent.agent_config if agent.agent_config is not None else {})
    return {
        **defaults, "model_spec": None, "skills": None, "preload_skills": [],
        **deepcopy(stored), "backend_id": agent.backend_id, "tool_approval_mode": "default",
    }


def skill_selection(options: dict) -> dict:
    """只冻结技能选择。skills 为 null 时按可用清单解析，空列表关闭披露。"""
    selection = {}
    for key in ("skills", "preload_skills"):
        if key not in options:
            continue
        values = options[key]
        if key == "skills" and values is None:
            selection[key] = None
            continue
        if not isinstance(values, list) or any(
            not isinstance(slug, str) or len(slug) > 64 or not SLUG.fullmatch(slug) for slug in values
        ):
            raise ValueError(f"{key} 必须是 Skill 标识列表")
        selection[key] = list(dict.fromkeys(values))
    return selection


def input_snapshot(defaults: dict, model_spec: str, selection: dict) -> dict:
    """单次输入覆盖不回写会话，排队和重试使用接收时的配置。"""
    return deepcopy({**defaults, "model_spec": model_spec, **selection})


def read_config_snapshot(metadata: object) -> dict:
    """被拒绝的输入可以没有执行配置。"""
    if metadata is None:
        return {}
    if not isinstance(metadata, dict):
        raise ValueError("执行配置必须是字典")
    snapshot = metadata.get("config_snapshot", {})
    if not isinstance(snapshot, dict):
        raise ValueError("运行配置快照必须是字典")
    return snapshot


def pop_config_snapshot(metadata: dict) -> dict:
    """Worker 单独接收运行配置，避免把配置带入图输入或流事件。"""
    snapshot = metadata.pop("config_snapshot", None)
    if not isinstance(snapshot, dict) or not snapshot.get("model_spec"):
        raise ValueError("缺少有效的运行配置快照")
    return deepcopy(snapshot)


def inherit_turn_config(metadata: dict, previous: AgentRun) -> dict:
    """同轮转向和恢复继承前段配置，新的执行段独立生成清单。"""
    config = dict(metadata)
    for key in (*SESSION_OPTIONS, "tool_approval_mode", "manifest", "manifest_fingerprint"):
        config.pop(key, None)
    config["config_snapshot"] = deepcopy(read_config_snapshot(previous.run_metadata))
    return config
