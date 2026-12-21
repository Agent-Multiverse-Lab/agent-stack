from datetime import datetime
from zoneinfo import ZoneInfo

from backend.agents.buildin.leader.prompts.v6 import (
    FILESYSTEM_CONTEXT_PROMPT,
    ORCHESTRATOR_AGENT_SYSTEM_PROMPT,
)
from backend.agents.buildin.leader.prompts.v6 import (
    TODO_MIDDLEWARE_SYSTEM_PROMPT as TODO_MIDDLEWARE_SYSTEM_PROMPT,
)
from backend.extensions.tools.builtin.collaboration import COLLABORATION_PROMPT


def build_prompt(context) -> str:
    current_time = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
    files = FILESYSTEM_CONTEXT_PROMPT.format(workdir=context.workdir)
    return (
        f"当前时间：{current_time}\n\n"
        f"{ORCHESTRATOR_AGENT_SYSTEM_PROMPT}\n\n"
        f"{COLLABORATION_PROMPT}\n\n"
        f"{files}\n\n"
        f"{context.system_prompt or ''}"
    )
