"""管理员查看账号并控制普通成员的访问状态。"""

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AdminUser
from backend.infrastructure.database import User, get_db
from backend.infrastructure.observability import logger
from backend.services.identity_service.auth import is_admin_user
from backend.services.identity_service.repository import UserRepository

from .schemas import ManagedUser, ManagedUserPage, UserStatusUpdate

router = APIRouter(prefix="/admin/users", tags=["user-admin"])


def _managed_user(user: User) -> ManagedUser:
    return ManagedUser(
        id=user.id, uid=user.uid, email=user.email,
        is_active=user.is_active, is_admin=is_admin_user(user),
    )


@router.get("")
async def list_users(
    current_user: AdminUser,
    q: str = Query("", max_length=255, pattern=r"^[^\x00]*$"),
    is_active: bool | None = None,
    page: int = Query(1, ge=1, le=2_147_483_647),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> ManagedUserPage:
    users, total = await UserRepository(session).list_for_admin(
        query=q.strip(), is_active=is_active, offset=(page - 1) * page_size, limit=page_size,
    )
    return ManagedUserPage(items=[_managed_user(user) for user in users], total=total)


@router.patch("/{user_id}")
async def set_user_status(
    payload: UserStatusUpdate,
    current_user: AdminUser,
    user_id: int = Path(ge=1, le=2_147_483_647),
    session: AsyncSession = Depends(get_db),
) -> ManagedUser:
    if user_id == current_user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Cannot change your own account status.")

    user = await UserRepository(session).lock_for_status_update(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
    if is_admin_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator accounts are protected.")

    user.is_active = payload.is_active
    result = _managed_user(user)
    actor_id = current_user.id
    await session.commit()
    logger.info("User status set: actor_id=%s, user_id=%s, is_active=%s.", actor_id, user_id, result.is_active)
    return result
