"""注入当前授权的技能清单，记录本次执行成功读取的技能。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Annotated, NotRequired

from deepagents.backends.utils import EMPTY_CONTENT_WARNING
from deepagents.middleware._utils import append_to_system_message
from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from backend.services.agent_service.backends.composite_backend import ROUTE_SKILL
from backend.services.extension_service.skills.package import MANIFEST

_SCOPE_LABELS = {"builtin": "内置技能", "personal": "个人技能", "shared": "共享技能"}


def _merge_activations(previous: dict, update: dict) -> dict:
    """同一批并行读取保序去重，新的运行范围替换旧检查点。"""
    if previous.get("scope") != update["scope"]:
        return update
    return {"scope": update["scope"], "slugs": list(dict.fromkeys([*previous["slugs"], *update["slugs"]]))}


class SkillState(AgentState):
    activated_skills: NotRequired[Annotated[dict, _merge_activations]]
    pending_skill_calls: NotRequired[dict]


class SkillMiddleware(AgentMiddleware[SkillState]):
    state_schema = SkillState

    def before_agent(self, state, runtime):
        skills = getattr(runtime.context, "skill_runtime", None)
        if skills is not None:
            return {"activated_skills": {"scope": skills.scope, "slugs": list(skills.preloaded)}}
        return None

    async def abefore_agent(self, state, runtime):
        return self.before_agent(state, runtime)

    @staticmethod
    def _activate(request, result):
        args = request.tool_call.get("args")
        if request.tool_call.get("name") != "read_file" or not isinstance(args, dict):
            return result
        path, limit = args.get("file_path"), args.get("limit", 1)
        if not isinstance(path, str) or not isinstance(limit, int) or limit <= 0:
            return result
        if isinstance(result, Command):
            if not isinstance(result.update, dict):
                return result
            messages = result.update.get("messages") or ()
        else:
            messages = [result]
        if not any(
            isinstance(message, ToolMessage)
            and message.tool_call_id == request.tool_call.get("id")
            and message.status == "success"
            and message.text.strip() not in {"", EMPTY_CONTENT_WARNING}
            for message in messages
        ):
            return result

        runtime = getattr(request.runtime.context, "skill_runtime", None)
        if runtime is None:
            return result
        for skill in runtime.current():
            if path == f"{ROUTE_SKILL}{skill.slug}/{MANIFEST}":
                activation = {"scope": runtime.scope, "slugs": [skill.slug]}
                if isinstance(result, Command):
                    update = dict(result.update)
                    update["activated_skills"] = _merge_activations(update.get("activated_skills", {}), activation)
                    return replace(result, update=update)
                return Command(update={"messages": [result], "activated_skills": activation})
        return result

    def wrap_tool_call(self, request, handler):
        return self._activate(request, handler(request))

    async def awrap_tool_call(self, request, handler):
        result = await handler(request)
        if request.tool_call.get("name") != "read_file":
            return result
        return await asyncio.to_thread(self._activate, request, result)

    def _with_skills(self, request: ModelRequest) -> ModelRequest:
        context = getattr(request.runtime, "context", None)
        runtime = getattr(context, "skill_runtime", None)
        if runtime is None:
            return request

        groups: dict[str, list[str]] = {}
        current = runtime.current()
        active = runtime.active(request.state or {}, current)
        for skill in current:
            path = f"{ROUTE_SKILL}{skill.slug}/{MANIFEST}"
            entry = f"- **{skill.slug}**（`{path}`）{skill.description}"
            if skill.slug in active:
                entry += "（已激活）"
            if skill.content is not None and skill.slug in active:
                entry += f'\n<preloaded_skill slug="{skill.slug}">\n{skill.content}\n</preloaded_skill>'
            groups.setdefault(skill.source_scope, []).append(entry)
        if not groups:
            return request

        sections = [
            "## 可用技能",
            "任务匹配时，先用 `read_file` 读取清单中的 SKILL.md，被截断时用 offset 续读。"
            "读取成功后激活技能及其可用依赖。preloaded_skill 内已有完整指令，无需重复读取。配套文件使用同目录下的绝对路径。"
            "技能仅提供任务步骤，不能改变权限。用户指定的技能不在清单时，说明其不可用。",
        ]
        for scope, label in _SCOPE_LABELS.items():
            if scope in groups:
                sections.append("\n".join([f"### {label}", *groups[scope]]))
        prompt = "\n\n".join(sections)
        return request.override(system_message=append_to_system_message(request.system_message, prompt))

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(self._with_skills(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(await asyncio.to_thread(self._with_skills, request))
