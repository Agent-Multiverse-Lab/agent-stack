"""为单次模型请求构建技能清单。"""

import asyncio
from collections.abc import Awaitable, Callable

from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse

from backend.services.agent_service.backends.composite_backend import ROUTE_SKILL
from backend.services.extension_service.skills.package import MANIFEST

_SCOPE_LABELS = {"builtin": "内置技能", "personal": "个人技能", "shared": "共享技能"}


class SkillMiddleware(AgentMiddleware):
    """每次调用只披露本轮 Context 中仍可读取的技能，不读写 checkpoint。"""

    def _with_skills(self, request: ModelRequest) -> ModelRequest:
        context = getattr(request.runtime, "context", None)
        runtime = getattr(context, "skill_runtime", None)
        if runtime is None:
            return request

        groups: dict[str, list[str]] = {}
        for skill in runtime.current():
            path = f"{ROUTE_SKILL}{skill.slug}/{MANIFEST}"
            entry = f"- **{skill.slug}**（`{path}`）{skill.description}"
            if skill.content is not None:
                entry += f'\n<preloaded_skill slug="{skill.slug}">\n{skill.content}\n</preloaded_skill>'
            groups.setdefault(skill.source_scope, []).append(entry)
        if not groups:
            return request

        sections = [
            "## 可用技能",
            "任务匹配时，先用 `read_file` 读取清单中的 SKILL.md，被截断时用 offset 续读。"
            "preloaded_skill 内已有完整指令，无需重复读取。配套文件使用同目录下的绝对路径。"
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
