import json
import uuid
from copy import deepcopy
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Self

from backend.services.extension_service.skills.runtime import SkillRuntime

DEFAULT_SUMMARY_TOOL_RESULT_TOKEN_LIMIT = 300


@dataclass(kw_only=True)
class BaseContext:
    """
    基础上下文
    """

    system_prompt: str = field(default="", metadata={"description": "系统提示词"})

    uid: str = field(default_factory=lambda: str(uuid.uuid4()), metadata={"description": "用户id"})

    thread_id: str = field(default_factory=lambda: str(uuid.uuid4()), metadata={"description": "对话id"})

    run_id: str = field(default="", metadata={"description": "当前 Agent Run ID"})

    created_by_run_id: str | None = field(default=None)

    request_id: str = field(default="", metadata={"description": "当前请求 ID"})

    tools: list = field(default_factory=list, metadata={"description": "工具集合"})

    provider_id: str = field(default="", metadata={"description": "模型供应商标识"})

    model: str = field(default="", metadata={"description": "agent使用的纯模型 ID"})

    summary_threshold: int = field(
        default=100,
        metadata={"description": "上下文摘要触发阈值，单位为 K tokens"},
    )

    summary_keep_messages: int = field(
        default=10,
        metadata={"description": "摘要后保留的最近消息数量"},
    )

    summary_prompt: str = field(
        default="",
        metadata={"description": "自定义上下文摘要提示词"},
    )

    summary_tool_result_token_limit: int = field(
        default=DEFAULT_SUMMARY_TOOL_RESULT_TOKEN_LIMIT,
        metadata={"description": "历史工具结果在上下文中保留的 token 上限"},
    )

    skill_root: str | Path | None = field(default=None, metadata={"description": "agent技能目录"})

    tool_approval_mode: str = field(default="default", init=False, repr=False)
    memory_query: str = field(default="", init=False, repr=False)
    worker_id: str = field(default="", init=False, repr=False)
    agent_slug: str = field(default="", init=False, repr=False)
    workdir_path: str | None = field(default=None, init=False, repr=False)
    skill_runtime: SkillRuntime | None = field(default=None, init=False, repr=False)

    mcps: list[str] = field(
        default_factory=list,
        metadata={"description": "本次运行启用的 MCP Server 名称；为空时使用全部已配置服务"},
    )

    @property
    def collaboration(self):
        from backend.services.agent_service.collaboration.dispatch import CollaborationService

        return CollaborationService(uid=self.uid, thread_id=self.thread_id, run_id=self.run_id)

    @classmethod
    def from_run(
        cls,
        *,
        uid: str,
        thread_id: str,
        run_id: str,
        request_id: str,
        model_spec: str,
        defaults: dict[str, Any] | None = None,
        created_by_run_id: str | None = None,
    ) -> Self:
        """由角色配置和已落库 Run 的身份、模型快照构造本次执行的上下文。"""
        if not all((uid, thread_id, run_id, request_id)):
            raise ValueError("Agent Run 缺少 uid、thread_id、run_id 或 request_id")
        if not isinstance(model_spec, str):
            raise ValueError("Agent Run 模型必须是 provider_id:model_id")
        provider_id, _, model_id = model_spec.partition(":")
        if not provider_id or not model_id:
            raise ValueError("Agent Run 模型必须是 provider_id:model_id")

        config = defaults if defaults is not None else {}
        validate_agent_config(config, cls)
        values = deepcopy(config)
        values.pop("model_spec", None)
        values.update(
            uid=uid, thread_id=thread_id, run_id=run_id, request_id=request_id,
            provider_id=provider_id, model=model_id,
        )
        if created_by_run_id is not None:
            values["created_by_run_id"] = created_by_run_id
        return cls(**values)

    def update_context(self, context: dict):
        "更新前端覆盖的参数"
        for k, v in context.items():
            if k not in {"skill_runtime", "workdir_path", "tool_approval_mode", "worker_id", "agent_slug", "memory_query"} and hasattr(self, k):
                setattr(self, k, v)


def validate_agent_config(config: object, context_class: type[BaseContext] | None = None) -> dict[str, Any]:
    """校验可持久化的 Agent 配置，已知 backend 时同时校验该角色的字段。"""
    if not isinstance(config, dict):
        raise ValueError("Agent Context 配置必须是字典")
    if {"uid", "run_id", "thread_id", "request_id", "worker_id", "agent_slug", "memory_query", "created_by_run_id", "parent_thread_id"} & config.keys():
        raise ValueError("Agent 预设配置不能包含 Run 身份")
    json.dumps(config, allow_nan=False)

    if context_class is not None:
        config_fields = ({item.name for item in fields(context_class) if item.init} - {"model", "provider_id"}) | {"model_spec"}
        unknown_fields = config.keys() - config_fields
        if unknown_fields:
            raise ValueError(f"未知 Agent Context 参数：{', '.join(sorted(unknown_fields))}")
    return config
