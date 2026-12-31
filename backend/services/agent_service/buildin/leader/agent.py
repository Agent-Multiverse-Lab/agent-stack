from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents import create_agent
from langchain.agents.middleware import (
    TodoListMiddleware,
    ToolRetryMiddleware,
)
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph

from backend.services.agent_service.backends.composite_backend import (
    create_composite_backend,
    create_custom_filesystem_middleware,
)
from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.base_state import BaseState
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.buildin.leader.prompt import TODO_MIDDLEWARE_SYSTEM_PROMPT, build_prompt
from backend.services.agent_service.middlewares.authorization import AuthorizationMiddleware
from backend.services.agent_service.middlewares.cooperation_middleware import CooperationMiddleware
from backend.services.agent_service.middlewares.memory_middleware import create_memory_middleware
from backend.services.agent_service.middlewares.model_retry_middleware import create_model_retry_middleware, retry_execution
from backend.services.agent_service.middlewares.sandbox_middleware import create_sandbox_middleware
from backend.services.agent_service.middlewares.skill_middleware import SkillMiddleware
from backend.services.agent_service.middlewares.steer_stop_middleware import SteerStopMiddleware
from backend.services.agent_service.middlewares.summary_middleware import (
    create_summary_middleware_from_context,
)
from backend.services.agent_service.middlewares.tool_approval import create_tool_approval_middleware
from backend.services.agent_service.middlewares.tool_lifecycle import ToolLifecycleMiddleware
from backend.services.extension_service.mcp.personal_runtime import with_personal_tools
from backend.services.extension_service.mcp.service import get_mcp_tools
from backend.services.extension_service.tools.builtin.ask_user import ask_user
from backend.services.extension_service.tools.builtin.calculator import calculator
from backend.services.extension_service.tools.builtin.call_image_mcp import call_image_mcp
from backend.services.extension_service.tools.builtin.collaboration import COLLABORATION_TOOLS
from backend.services.extension_service.tools.builtin.image import edit_image, generate_image
from backend.services.extension_service.tools.builtin.mysql import mysql_tools_for
from backend.services.extension_service.tools.builtin.ocr_parse_file import ocr_parse_file
from backend.services.extension_service.tools.builtin.present_artifacts import present_artifacts
from backend.services.extension_service.tools.builtin.skill_tools import SKILL_TOOLS
from backend.services.extension_service.tools.builtin.thread_messages import thread_message_tools
from backend.services.extension_service.tools.builtin.web import web_fetch, web_search
from backend.services.model_service import load_chat_model


class LeaderAgent(BaseAgent):
    """具备规划、交付与协作工具的通用执行图。"""

    name = "leader_agent"
    description = "通用多智能体编排器"
    context = LeaderAgentContext
    agent_context = LeaderAgentContext
    model_retry_times = 3
    builtin_tools = (
        *SKILL_TOOLS, *COLLABORATION_TOOLS, ask_user, calculator, ocr_parse_file, present_artifacts,
        web_search, web_fetch, generate_image, edit_image, call_image_mcp,
    )

    async def _create_middlewares(self, context, *, chat_model: BaseChatModel):
        memory = await create_memory_middleware(context)
        backend = create_composite_backend(context, include_memory=memory is not None)
        return [
            ToolLifecycleMiddleware(),
            create_tool_approval_middleware(context),
            SteerStopMiddleware(),
            CooperationMiddleware(),
            create_sandbox_middleware(),
            create_custom_filesystem_middleware(
                context=context,
                backend=backend,
            ),
            create_summary_middleware_from_context(
                context,
                backend=backend,
                model=chat_model,
            ),
            *([memory] if memory is not None else []),
            PatchToolCallsMiddleware(),
            create_model_retry_middleware(max_retries=self.model_retry_times),
            ToolRetryMiddleware(max_retries=5, retry_on=retry_execution),
            TodoListMiddleware(system_prompt=TODO_MIDDLEWARE_SYSTEM_PROMPT),
        ]

    async def resolve_tools(self, context):
        mcp_tools = await with_personal_tools(context, await get_mcp_tools(context.mcps))
        history_tools = await thread_message_tools(context)
        tools = [*self.builtin_tools, *mysql_tools_for(context.uid), *history_tools, *mcp_tools]
        return tools, {tool.name for tool in mcp_tools}

    async def get_agent(self, context=None) -> CompiledStateGraph:
        """消费已组装的 Context；不在构图过程中重新解析运行配置。"""
        runtime_context = context or self.context()
        tools, _ = await self.tools_for_graph(runtime_context)
        chat_model = await load_chat_model(
            provider_id=runtime_context.provider_id,
            model_id=runtime_context.model,
        )
        return await self._build_agent(runtime_context, tools=tools, chat_model=chat_model)

    async def _build_agent(
        self,
        runtime_context: LeaderAgentContext,
        *,
        tools: list[BaseTool],
        chat_model: BaseChatModel,
    ) -> CompiledStateGraph:
        middleware = await self._create_middlewares(runtime_context, chat_model=chat_model)
        middleware.extend([AuthorizationMiddleware(tools, middleware), SkillMiddleware()])
        return create_agent(
            model=chat_model,
            tools=tools,
            system_prompt=build_prompt(runtime_context),
            state_schema=BaseState,
            context_schema=type(runtime_context),
            checkpointer=self.get_checkpointer(),
            store=self.get_store(),
            middleware=middleware,
        )  # ty:ignore[invalid-return-type]
