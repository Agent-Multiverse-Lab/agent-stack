"""面向专项任务的共用执行图。"""

from langchain.agents import create_agent

from backend.services.agent_service.backends.composite_backend import create_composite_backend, create_custom_filesystem_middleware
from backend.services.agent_service.base_agent import BaseAgent
from backend.services.agent_service.buildin.subagents.subagent_context import SubAgentContext
from backend.services.agent_service.middlewares.authorization import AuthorizationMiddleware
from backend.services.agent_service.middlewares.cooperation_middleware import CooperationMiddleware
from backend.services.agent_service.middlewares.image_validation_middleware import (
    ImageValidationMiddleware,
    create_image_validation_middleware,
)
from backend.services.agent_service.middlewares.model_retry_middleware import create_model_retry_middleware
from backend.services.agent_service.middlewares.sandbox_middleware import create_sandbox_middleware
from backend.services.agent_service.middlewares.skill_middleware import SkillMiddleware
from backend.services.agent_service.middlewares.steer_stop_middleware import SteerStopMiddleware
from backend.services.agent_service.middlewares.tool_approval import create_tool_approval_middleware
from backend.services.agent_service.middlewares.tool_lifecycle import ToolLifecycleMiddleware
from backend.services.extension_service.mcp.personal_runtime import with_personal_tools
from backend.services.extension_service.mcp.service import get_mcp_server_errors, get_mcp_tools, list_mcp_servers
from backend.services.extension_service.tools.builtin.call_image_mcp import call_image_mcp
from backend.services.extension_service.tools.builtin.collaboration import COLLABORATION_PROMPT, COLLABORATION_TOOLS
from backend.services.extension_service.tools.builtin.knowledge import (
    find_kb_document,
    knowledge_search,
    list_kbs,
    open_kb_document,
    search_file,
)
from backend.services.extension_service.tools.builtin.mysql import mysql_tools_for
from backend.services.extension_service.tools.builtin.ocr_parse_file import ocr_parse_file
from backend.services.extension_service.tools.builtin.skill_tools import SKILL_TOOLS
from backend.services.extension_service.tools.builtin.web import web_fetch, web_search
from backend.services.model_service import load_chat_model


def _create_middlewares(context: SubAgentContext, *, tools, mcp_tool_names: set[str]):
    backend = create_composite_backend(context, include_memory=False)
    middleware = [
        ToolLifecycleMiddleware(),
        create_tool_approval_middleware(context),
        create_sandbox_middleware(),
        *([SteerStopMiddleware()] if context.request_id else []),
        CooperationMiddleware(),
        create_custom_filesystem_middleware(context=context, backend=backend),
        create_model_retry_middleware(max_retries=SubAgentGraph.model_retry_times),
    ]
    return [
        *middleware,
        AuthorizationMiddleware(tools, middleware),
        SkillMiddleware(),
        create_image_validation_middleware(tool_names=mcp_tool_names),
    ]


class SubAgentGraph(BaseAgent):
    name: str = "专项任务"
    description: str = "按配置构建专项任务执行图"
    agent_context = SubAgentContext
    model_retry_times = 1
    builtin_tools = (
        *SKILL_TOOLS,
        list_kbs, knowledge_search, search_file, find_kb_document, open_kb_document, ocr_parse_file, call_image_mcp,
        *COLLABORATION_TOOLS, web_search, web_fetch,
    )

    async def resolve_tools(self, context):
        mcp_tools = await with_personal_tools(context, await get_mcp_tools(context.mcps))
        if context.require_mcp_tools or context.mcps:
            ImageValidationMiddleware.validate_mcp_tools(
                mcp_tools,
                context.mcps,
                list_mcp_servers(),
                get_mcp_server_errors(),
            )
        tools = [*self.builtin_tools, *mysql_tools_for(context.uid), *mcp_tools]
        return tools, {tool.name for tool in mcp_tools}

    async def get_agent(self, context: SubAgentContext):
        """使用当前会话的执行配置，专项 Agent 也可独立发起协作。"""
        tools, mcp_tool_names = await self.tools_for_graph(context)
        chat_model = await load_chat_model(
            provider_id=context.provider_id,
            model_id=context.model,
        )
        return await self._build_agent(context, tools=tools, chat_model=chat_model, mcp_tool_names=mcp_tool_names)

    async def _build_agent(self, context, *, tools, chat_model, mcp_tool_names=None):
        return create_agent(
            model=chat_model,
            system_prompt=f"{context.system_prompt or ''}\n\n{COLLABORATION_PROMPT}",
            tools=tools,
            middleware=_create_middlewares(context, tools=tools, mcp_tool_names=mcp_tool_names or set()),
            context_schema=SubAgentContext,
            checkpointer=self.get_checkpointer(),
            store=self.get_store(),
        )
