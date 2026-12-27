"""个人 API 密钥的签发和使用。"""

import hmac
import secrets
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import PersonalApiKey, User
from backend.infrastructure.database.personal_keys import KeyAccess
from backend.services.identity_service.auth import password_version
from backend.services.identity_service.key_repository import PersonalKeyRepository

KEY_PREFIX = "amk_"


def key_digest(secret: str) -> str:
    return sha256(secret.encode()).hexdigest()


async def issue_key(
    db: AsyncSession, user: User, *, request_id: str, name: str,
    access_level: KeyAccess, expires_at: datetime | None,
) -> tuple[PersonalApiKey, str] | None:
    now = datetime.now(UTC)
    if expires_at is not None and expires_at <= now:
        raise ValueError("过期时间必须晚于当前时间")

    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    key = await PersonalKeyRepository(db).issue(
        uid=user.uid, request_id=request_id, password_version=password_version(user.password_hash),
        key_hash=key_digest(secret), key_prefix=secret[:12], name=name, access_level=access_level,
        created_at=now, expires_at=expires_at.astimezone(UTC) if expires_at else None,
    )
    if key is None:
        return None
    await db.commit()
    return key, secret


async def authenticate_key(db: AsyncSession, digest: str, required: KeyAccess) -> User | None:
    row = await PersonalKeyRepository(db).lock_credential(digest)
    if row is None:
        return None
    key, user = row
    now = datetime.now(UTC)
    expiry = key.expires_at
    if expiry is not None:
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if expiry <= now:
            return None
    if not hmac.compare_digest(key.password_version, password_version(user.password_hash)):
        return None
    if key.access_level != required:
        raise PermissionError("该密钥未获此权限")

    # 记录的是通过鉴权的时刻，在检索等耗时操作前释放锁。
    key.last_used_at = now
    await db.commit()
    return user
