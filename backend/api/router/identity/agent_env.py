"""账户本人管理沙箱命令环境。"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.agent_service.environment import ProbeUnavailable, verify_environment
from backend.services.agent_service.repositories.agent_env import EncryptionUnavailable, EnvironmentChanged, read_environment, replace_environment

from .auth import AuthRoute
from .schemas import AgentEnvironmentUpdate, AgentEnvironmentVerification, AgentEnvironmentView

router = APIRouter(prefix="/auth/me/agent-env", tags=["auth"], route_class=AuthRoute)


@router.get("")
async def get_agent_environment(current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db)) -> AgentEnvironmentView:
    """读取当前账户的变量名。"""
    row = await read_environment(session, current_user.uid)
    return AgentEnvironmentView(revision=row.revision, names=sorted(row.variables))


@router.put("")
async def save_agent_environment(payload: AgentEnvironmentUpdate, current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db)) -> AgentEnvironmentView:
    """保存后仍只返回变量名。"""
    changes = {name: value.get_secret_value() if value is not None else None for name, value in payload.env.items()}
    try:
        row = await replace_environment(session, current_user.uid, payload.revision, changes)
        await session.commit()
    except EnvironmentChanged:
        raise HTTPException(409, "配置已更新，请刷新后再保存") from None
    except EncryptionUnavailable:
        raise HTTPException(503, "环境变量加密服务不可用") from None
    except PermissionError:
        raise HTTPException(403, "账户不可用") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return AgentEnvironmentView(revision=row.revision, names=sorted(row.variables))


@router.post("/verify")
async def verify_agent_environment(current_user: AuthenticatedUser, session: AsyncSession = Depends(get_db)) -> AgentEnvironmentVerification:
    """验证已保存配置，拒绝展示过期结果。"""
    try:
        revision, matches = await verify_environment(session, current_user.uid)
    except EnvironmentChanged:
        raise HTTPException(409, "验证期间配置已更新，请刷新后重试") from None
    except ProbeUnavailable:
        raise HTTPException(503, "环境验证失败，请检查沙箱状态后重试") from None
    return AgentEnvironmentVerification(revision=revision, verified_at=datetime.now(UTC), matches=matches)
