import hmac
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import jwt
from fastapi import HTTPException, status
from passlib.context import CryptContext

from backend.configs import config
from backend.database import User
from backend.utils import logger

password_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


def verify_required_auth_settings() -> None:
    if not config.jwt_secret:
        logger.error("Missing JWT_SECRET configuration.")
        raise RuntimeError("Missing JWT_SECRET configuration.")


def get_jwt_key() -> bytes:
    verify_required_auth_settings()
    return sha256(config.jwt_secret.encode("utf-8")).digest()


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_context.verify(password, password_hash)


def _password_version(password_hash: str) -> str:
    """绑定当前密码版本，JWT 中不公开数据库的密码哈希。"""
    return hmac.digest(get_jwt_key(), b"am:password-version\0" + password_hash.encode(), "sha256").hex()


def token_matches_user(payload: dict[str, Any], user: User) -> bool:
    version = payload.get("pwdv")
    return (
        payload.get("sub") == str(user.id)
        and payload.get("uid") == user.uid
        and isinstance(version, str)
        and version.isascii()
        and hmac.compare_digest(version, _password_version(user.password_hash))
    )


def create_access_token(
    user_id: int | str,
    uid: str,
    email: str,
    *,
    password_hash: str,
    is_active: bool = True,
) -> str:
    verify_required_auth_settings()
    logger.info("Creating access token: user_id=%s.", user_id)
    expire_at = datetime.now(UTC) + timedelta(minutes=config.jwt_expire_minutes)
    payload = {
        "sub": str(user_id),
        "uid": uid,
        "email": email,
        "pwdv": _password_version(password_hash),
        "is_active": is_active,
        "exp": expire_at,
    }
    return jwt.encode(payload, get_jwt_key(), algorithm=config.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    verify_required_auth_settings()
    try:
        payload = jwt.decode(
            token,
            get_jwt_key(),
            algorithms=[config.jwt_algorithm],
        )
    except jwt.InvalidTokenError as exc:
        logger.warning("Access token decode failed.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token is invalid or expired.",
        ) from exc

    if "sub" not in payload or "uid" not in payload or "email" not in payload:
        logger.warning("Access token payload validation failed.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access token payload is invalid.",
        )
    return payload


def is_admin_user(user: User) -> bool:
    admin_emails = {
        value.strip().casefold()
        for value in config.admin_emails.split(",")
        if value.strip()
    }
    return str(user.email).casefold() in admin_emails
