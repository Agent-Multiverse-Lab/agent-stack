"""根据本次执行已准备的资源生成清单。正文、路径和访问凭证不进入清单。"""

import hashlib
import json
import os

from langchain_core.tools import BaseTool

from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.execution.input_config import context_values


def fingerprint(payload: dict) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def build_manifest(
    *,
    run_type: str,
    agent_slug: str,
    backend_id: str,
    context: BaseContext,
    tools: list[BaseTool],
    mcp_names: set[str],
    skills: list[str] | None,
    preload_skills: list[str] | None,
    model_retry_times: int,
) -> dict:
    if context.skill_runtime is None:
        raise ValueError("尚未准备本次执行的 Skill")
    model_spec = f"{context.provider_id}:{context.model}"
    config = context_values(context)
    if config.get("skill_root") is not None:
        config["skill_root"] = str(config["skill_root"])
    config.update(
        model_spec=model_spec, tool_approval_mode=context.tool_approval_mode,
        skills=skills, preload_skills=preload_skills or [],
    )
    servers = {
        server for tool in tools if tool.name in mcp_names
        if isinstance(server := (tool.metadata or {}).get("mcp_server"), str)
    }
    # 即使用户没有选择某个技能，其声明也可能限制当前图的工具，重试时必须核对。
    runtime = context.skill_runtime
    gates = {}
    if runtime.gated_tools or runtime.gated_mcps:
        gates = {"skill_dependencies": {"tools": sorted(runtime.gated_tools), "mcps": sorted(runtime.gated_mcps)}}
    return {
        "manifest_version": 1,
        "run_type": run_type,
        "agent": {"slug": agent_slug, "backend_id": backend_id},
        "model": {"spec": model_spec},
        "tool_approval_mode": context.tool_approval_mode,
        "resources": {
            "tools": sorted(tool.name for tool in tools),
            "mcps": sorted(servers),
            "mcp_tools": sorted(mcp_names),
            "skills": runtime.snapshot(),
            **gates,
        },
        "limits": {
            "model_retry_times": model_retry_times,
            "summary_threshold": context.summary_threshold,
            "summary_keep_messages": context.summary_keep_messages,
            "summary_tool_result_token_limit": context.summary_tool_result_token_limit,
        },
        "config_digest": fingerprint(config),
        "code_revision": os.getenv("AGENT_STACK_CODE_REVISION", "").strip() or "unresolved",
    }
