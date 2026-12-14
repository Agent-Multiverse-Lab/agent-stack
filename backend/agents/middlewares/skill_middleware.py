"""使用本次 Run 的可读目录，避免复用 checkpoint 中已经过期的 Skill 清单。"""

from deepagents.middleware.skills import SkillsMiddleware as DeepAgentsSkillsMiddleware


class SkillsMiddleware(DeepAgentsSkillsMiddleware):
    """恢复中断可能跳过 before_agent。将清单限制在单次模型请求中。"""

    def before_agent(self, state, runtime, config):
        return None

    async def abefore_agent(self, state, runtime, config):
        return None

    @staticmethod
    def _current(request, skills):
        return request.override(state={**request.state, "skills_load_errors": [], **skills})

    def wrap_model_call(self, request, handler):
        skills = super().before_agent({"messages": request.messages}, request.runtime, {})
        return super().wrap_model_call(self._current(request, skills), handler)

    async def awrap_model_call(self, request, handler):
        skills = await super().abefore_agent({"messages": request.messages}, request.runtime, {})
        return await super().awrap_model_call(self._current(request, skills), handler)
