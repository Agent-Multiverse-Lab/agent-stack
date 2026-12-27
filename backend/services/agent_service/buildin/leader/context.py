from dataclasses import dataclass, field

from backend.configs.config import config as sys_config
from backend.services.agent_service.base_context import BaseContext


@dataclass
class LeaderAgentContext(BaseContext):
    """LeaderAgent 的创作编排上下文。"""

    system_prompt: str = field(default="")
    sub_model: str = field(default="dashscope:qwen3.5-plus")
    image_model: str = field(
        default=sys_config.image_model,
        metadata={"description": "图片生成模型名称"},
    )
