"""个人 MCP 的读写始终绑定认证用户，更新时复核表单或工具持有的修订。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import User

from .models import PersonalMcp


class RevisionConflict(Exception):
    """连接已更改，拒绝过期操作。"""


def _owned(uid: str):
    return select(PersonalMcp).join(User, User.uid == PersonalMcp.uid).where(
        PersonalMcp.uid == uid, User.is_active.is_(True),
    )


async def reserve_slot(db: AsyncSession, uid: str) -> None:
    """按用户串行化创建，限制一次运行发现的个人服务数量。"""
    owner = await db.scalar(select(User.uid).where(User.uid == uid, User.is_active.is_(True)).with_for_update())
    if owner is None:
        raise LookupError
    count = await db.scalar(select(func.count()).select_from(PersonalMcp).where(PersonalMcp.uid == uid))
    if count >= 16:
        raise ValueError


async def list_owned(db: AsyncSession, uid: str, *, enabled_only: bool = False) -> list[PersonalMcp]:
    query = _owned(uid).order_by(PersonalMcp.slug)
    if enabled_only:
        query = query.where(PersonalMcp.enabled.is_(True))
    return list((await db.execute(query)).scalars())


async def require_owned(
    db: AsyncSession, uid: str, slug: str, revision: str, *, lock: bool = True,
) -> PersonalMcp:
    query = _owned(uid).where(PersonalMcp.slug == slug).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update(of=PersonalMcp)
    row = await db.scalar(query)
    if row is None:
        raise LookupError
    if row.revision != revision:
        raise RevisionConflict
    return row
