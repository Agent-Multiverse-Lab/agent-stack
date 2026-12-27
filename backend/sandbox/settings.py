"""个人运行环境摘要。只回传可见会话，控制操作使用登录态归属。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import AgentRun, AgentSession
from backend.sandbox import management as docker_sandbox_service
from backend.sandbox import operations
from backend.services.agent_service.repositories import AgentSessionRepository


async def status(db: AsyncSession, uid: str) -> dict:
    visible = AgentSessionRepository.accessible_sessions(uid).with_only_columns(AgentSession.id)
    runs = await db.execute(
        select(AgentRun.id, AgentRun.thread_id, AgentRun.agent_status.label("status"))
        .where(
            AgentRun.uid == uid,
            AgentRun.agent_session_id.in_(visible),
            AgentRun.agent_status.in_(operations.ACTIVE_STATES),
        )
        .order_by(AgentRun.created_at.desc())
    )
    result = {
        "provider": config.sandbox_provider,
        "active_runs": runs.mappings().all(),
        "busy": await operations.busy(db, uid),
        "active_operations": 0,
        "instances": [],
        "unavailable": False,
    }
    if config.sandbox_provider == "docker":
        items = await docker_sandbox_service.list_instances(db, uid)
        result["instances"] = [{"state": item["status"], "generation": item["generation"], "scope": "run"} for item in items]
        result["active_operations"] = sum(len(item["commands"]) for item in items)
    else:
        # 结束查询事务，避免多个等待沙箱响应的请求占满 API 连接池。
        await db.commit()
        try:
            response = await operations.request_operation(uid, "status")
            items = response["instances"]
            result["instances"] = items
            result["active_operations"] = sum(1 for item in items if item["busy"])
            result["busy"] = result["busy"] or bool(result["active_operations"])
        except (BlockingIOError, RuntimeError, TimeoutError):
            result["unavailable"] = True
    return result


async def manage(db: AsyncSession, uid: str, generation: str, *, rebuild: bool) -> dict:
    if config.sandbox_provider != "cube" or await operations.busy(db, uid):
        raise BlockingIOError("环境正忙或不支持此操作")
    await db.commit()
    return await operations.request_operation(uid, "rebuild" if rebuild else "disk", generation)
