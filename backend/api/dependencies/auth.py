"""FastAPI 请求的登录用户和管理员依赖。"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.middleware.auth import PERSONAL_KEY_OPERATIONS
from backend.database import User, get_db
from backend.service.personal_keys import authenticate_key
from backend.utils.auth import is_admin_user, token_matches_user


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    digest = getattr(request.state, "personal_key_digest", None)
    if digest is not None:
        # 按最终匹配的路由复核。个人密钥身份不写入通用登录缓存。
        required = PERSONAL_KEY_OPERATIONS.get((request.method, request.scope["route"].path))
        if required is None:
            raise HTTPException(403, "此接口不接受个人密钥")
        try:
            user = await authenticate_key(db, digest, required)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        if user is None:
            raise HTTPException(401, "密钥无效或已过期")
        return user

    user = getattr(request.state, "user", None)
    if isinstance(user, User):
        return user

    payload = getattr(request.state, "auth_payload", None)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided.",
        )

    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token payload is invalid.",
        ) from exc

    user = await db.get(User, user_id)

    if user is None or not user.is_active or not token_matches_user(payload, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user was not found.",
        )

    request.state.user = user
    return user


AuthenticatedUser = Annotated[User, Depends(get_current_user)]


async def get_current_admin_user(
    current_user: AuthenticatedUser,
) -> User:
    if not is_admin_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator permission is required.",
        )
    return current_user


AdminUser = Annotated[User, Depends(get_current_admin_user)]
