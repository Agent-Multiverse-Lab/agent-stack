"""聊天提及候选。返回名称和标识，不加载消息或连接 MCP。"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.api.errors import agent_response
from backend.infrastructure.database import get_db
from backend.services.agent_service.repositories import AgentRepository, AgentSessionRepository
from backend.services.agent_service.sessions.access import dialog_run_type, require_thread
from backend.services.extension_service.mcp.personal import enabled_servers, server_name
from backend.services.extension_service.mcp.service import list_mcp_servers, selected_mcp_servers

from .schemas import MentionSessionItem

router = APIRouter(prefix="/mention", tags=["mention"])


@router.get("/sessions")
async def search_mention_sessions(
    current_user: AuthenticatedUser,
    query: str = Query("", max_length=256),
    db: AsyncSession = Depends(get_db),
) -> list[MentionSessionItem]:
    """沿用会话列表的可见性与排序，仅按标题检索。"""
    rows = await AgentSessionRepository(db).list_top_level_for_user(
        uid=str(current_user.uid), query=query.strip() or None, limit=10,
    )
    return [
        MentionSessionItem(thread_id=session.thread_id, title=session.title, updated_at=session.updated_at)
        for session, _ in rows
    ]


@router.get("/mcps")
async def list_mention_mcps(
    current_user: AuthenticatedUser,
    agent_id: str,
    thread_id: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[str]:
    """已有会话使用与执行服务一致的配置快照，空名单表示所有已启用服务。"""
    snapshot = None
    run_type = "chat"
    if thread_id is not None:
        session = await agent_response(
            require_thread(AgentSessionRepository(db), str(current_user.uid), thread_id)
        )
        if session.agent_id != agent_id:
            raise HTTPException(404, "会话未绑定此智能体")
        snapshot = session.config_snapshot
        run_type = await agent_response(dialog_run_type(db, session))
    agent = await AgentRepository(db).get_by_slug_for_run_type(slug=agent_id, run_type=run_type)
    if agent is None:
        raise HTTPException(404, "智能体不存在")
    role = selected_mcp_servers((agent.agent_config or {}).get("mcps"))
    selected = selected_mcp_servers(snapshot.get("mcps")) if snapshot is not None else set()
    if role or selected:
        return [
            name for name in list_mcp_servers()
            if (not role or name in role) and (not selected or name in selected)
        ]
    personal = await enabled_servers(db, str(current_user.uid))
    return [*list_mcp_servers(), *(server_name(row.slug) for row in personal)]
