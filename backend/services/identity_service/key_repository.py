"""个人密钥的归属查询和凭据锁。"""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import PersonalApiKey, User


class PersonalKeyRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def issue(self, **values) -> PersonalApiKey | None:
        """并发重试仅一次插入成功。撤销保留唯一约束占位。"""
        return await self.db.scalar(
            insert(PersonalApiKey)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["uid", "request_id"])
            .returning(PersonalApiKey)
        )

    def _owned(self, uid: str, version: str):
        return select(PersonalApiKey).where(
            PersonalApiKey.uid == uid,
            PersonalApiKey.password_version == version,
            PersonalApiKey.revoked_at.is_(None),
        )

    async def list_owned(self, uid: str, version: str) -> list[PersonalApiKey]:
        rows = await self.db.execute(self._owned(uid, version).order_by(PersonalApiKey.id.desc()))
        return list(rows.scalars())

    async def lock_owned(self, uid: str, version: str, key_id: int) -> PersonalApiKey | None:
        return await self.db.scalar(
            self._owned(uid, version).where(PersonalApiKey.id == key_id).with_for_update()
        )

    async def lock_credential(self, digest: str):
        """鉴权和撤销共用行锁，防止在等待变更后沿用旧权限。"""
        rows = await self.db.execute(
            select(PersonalApiKey, User)
            .join(User, User.uid == PersonalApiKey.uid)
            .where(
                PersonalApiKey.key_hash == digest,
                PersonalApiKey.is_enabled.is_(True),
                PersonalApiKey.revoked_at.is_(None),
                User.is_active.is_(True),
            )
            .with_for_update(of=PersonalApiKey)
        )
        return rows.one_or_none()
