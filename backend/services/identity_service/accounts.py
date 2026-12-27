"""账号的创建、认证和查询。"""

from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import User
from backend.infrastructure.observability import logger

from .auth import InvalidToken, create_access_token, hash_password, token_matches_user, verify_password
from .repository import UserRepository


class EmailAlreadyRegistered(ValueError):
    pass


class InvalidCredentials(ValueError):
    pass


class AccountDisabled(ValueError):
    pass


async def register_user(db: AsyncSession, *, email: str, password: str) -> User:
    email = email.lower()
    logger.info("Registration requested: email=%s.", email)
    users = UserRepository(db)
    if await users.get_by_email(email) is not None:
        logger.warning("Registration rejected; email already exists: %s.", email)
        raise EmailAlreadyRegistered("Email already exists.")

    user = await users.create(email=email, password_hash=hash_password(password))
    await db.commit()
    await db.refresh(user)
    logger.info("User registered: user_id=%s.", user.id)
    return user


async def login_user(db: AsyncSession, *, email: str, password: str) -> tuple[User, str]:
    email = email.lower()
    logger.info("Login requested: email=%s.", email)
    user = await UserRepository(db).get_by_email(email)
    if user is None or not verify_password(password, cast(str, user.password_hash)):
        logger.warning("Login failed: email=%s.", email)
        raise InvalidCredentials("Invalid email or password.")
    if not user.is_active:
        logger.warning("Login rejected; user is disabled: user_id=%s.", user.id)
        raise AccountDisabled("User is disabled.")

    token = create_access_token(
        user_id=cast(int, user.id),
        uid=cast(str, user.uid),
        email=cast(str, user.email),
        is_active=cast(bool, user.is_active),
        password_hash=cast(str, user.password_hash),
    )
    logger.info("Login succeeded: user_id=%s.", user.id)
    return user, token


async def require_active_user(db: AsyncSession, payload: dict[str, Any]) -> User:
    """按令牌主体重新检查账号，不依赖签发时的启用状态。"""
    subject = payload.get("sub")
    if subject is None:
        raise InvalidToken("Access token payload is invalid.")
    try:
        user_id = int(subject)
    except (TypeError, ValueError) as exc:
        raise InvalidToken("Access token payload is invalid.") from exc

    user = await db.get(User, user_id)
    if user is None or not user.is_active or not token_matches_user(payload, user):
        raise InvalidToken("Authenticated user was not found.")
    return user


async def get_user_by_uid(db: AsyncSession, uid: str) -> User | None:
    return await UserRepository(db).get_by_uid(uid)


class InvalidNewPassword(ValueError):
    pass


class CredentialsChanged(RuntimeError):
    pass


async def change_password(db: AsyncSession, user: User, current: str, new: str) -> None:
    previous_hash = cast(str, user.password_hash)
    if not verify_password(current, previous_hash):
        raise InvalidCredentials("Incorrect current password.")
    if not new.strip() or new == current:
        raise InvalidNewPassword("Choose a different, non-blank password.")
    changed = await UserRepository(db).replace_password(
        user_id=cast(int, user.id),
        uid=cast(str, user.uid),
        previous_hash=previous_hash,
        password_hash=hash_password(new),
    )
    if not changed:
        raise CredentialsChanged("Account credentials changed. Sign in again.")
    await db.commit()
