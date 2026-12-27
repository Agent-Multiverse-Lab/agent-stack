from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import User


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_email(self, email: str) -> User | None:
        return await self.session.scalar(select(User).where(User.email == email))

    async def get_by_uid(self, uid: str) -> User | None:
        """按业务 UID 读取用户。"""
        return await self.session.scalar(select(User).where(User.uid == uid))

    async def replace_password(
        self, *, user_id: int, uid: str, previous_hash: str, password_hash: str
    ) -> bool:
        """仅替换已验证的那一版密码，避免并发改密互相覆盖。"""
        changed = await self.session.scalar(
            update(User)
            .where(
                User.id == user_id,
                User.uid == uid,
                User.is_active.is_(True),
                User.password_hash == previous_hash,
            )
            .values(password_hash=password_hash)
            .returning(User.id)
        )
        return changed is not None

    async def create(
        self,
        *,
        email: str,
        password_hash: str,
        uid: str | None = None,
    ) -> User:
        user = User(
            email=email,
            uid=uid or str(uuid4()),
            password_hash=password_hash,
        )
        self.session.add(user)
        await self.session.flush()
        return user
