"""HTTP 边界根据登录身份逐次解析实际库与权限。"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.services.knowledge_service.access import authorize, principal

Database = Annotated[AsyncSession, Depends(get_db)]


async def require_admin(user: AuthenticatedUser, db: Database):
    actor = await principal(db, user.uid)
    if actor.role not in {"admin", "superadmin"}:
        raise HTTPException(403, "需要管理员权限")
    return actor


async def check_personal_route(request: Request, user: AuthenticatedUser, db: Database):
    """兼容个人库。管理员被降级后不能借旧路由继续修改受管库。"""
    await require_personal_access(request.path_params.get("kb_id"), user, db)


async def require_personal_access(kb_id, user, db):
    from sqlalchemy import select

    from backend.infrastructure.database.models import KnowledgeBase

    if kb_id:
        managed = await db.scalar(select(KnowledgeBase.settings["_managed"].as_boolean()).where(KnowledgeBase.kb_id == kb_id, KnowledgeBase.uid == user.uid))
        if managed is True:
            await require_admin(user, db)


async def read(kb_id: str, user: AuthenticatedUser, db: Database):
    return await authorize(db, user.uid, kb_id)


async def manage(kb_id: str, user: AuthenticatedUser, db: Database):
    return await authorize(db, user.uid, kb_id, manage=True, lock=True)


Read = Annotated[tuple, Depends(read)]
Manage = Annotated[tuple, Depends(manage)]
