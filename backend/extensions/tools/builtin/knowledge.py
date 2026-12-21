from typing import Any

from langchain.tools import ToolRuntime
from langchain_tavily import TavilySearch

from backend.configs import config as sys_config
from backend.database import get_session_maker
from backend.extensions.tools.registry import ToolMetadata, register, register_tool
from backend.service.knowledge_service import agent_search


def _build_tavily_tool(max_results: int = 5) -> TavilySearch:
    return TavilySearch(
        name="web_search",
        max_results=max_results,
        tavily_api_key=sys_config.tavily_api_key or None,
    )


web_search = register_tool(
    _build_tavily_tool(max_results=5),
    ToolMetadata(
        category="knowledge",
        tags=["搜索"],
        display_name="网络搜索",
        config_guide="在服务端配置 TAVILY_API_KEY。",
    ),
)


@register(
    description="用自然语言检索当前会话选择的知识库。只选一个库时可省略 kb_id，多个库时可先省略以查看可选范围。",
    category="knowledge",
    tags=["知识库"],
    display_name="知识库检索",
)
async def knowledge_search(
    query: str,
    runtime: ToolRuntime,
    kb_id: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    context = runtime.context
    try:
        async with get_session_maker()() as db:
            return await agent_search(
                db,
                uid=context.uid,
                thread_id=context.thread_id,
                run_id=context.run_id,
                query=query,
                kb_id=kb_id,
                limit=limit,
            )
    except (ValueError, LookupError) as exc:
        return {"error": str(exc)}
