"""统一注册会话协议。固定资源路径先于目录中的角色标识。"""

from fastapi import APIRouter

from . import capabilities, directory, events, threads, turns

public_agents_router = APIRouter(prefix="/v1/agents", tags=["agents-public-v1"])
public_agents_router.include_router(threads.router)
public_agents_router.include_router(turns.router)
public_agents_router.include_router(events.router)
public_agents_router.include_router(capabilities.router)
public_agents_router.include_router(directory.router)
