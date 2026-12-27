from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from backend.infrastructure.database.models import User

_ADMIN_FIELDS = load_only(User.id, User.uid, User.email, User.is_active, raiseload=True)


class UserRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_email(self, email: str) -> User | None:
        return await self.session.scalar(select(User).where(User.email == email, User.is_app_user.is_(False)))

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

    async def list_for_admin(
        self, *, query: str, is_active: bool | None, offset: int, limit: int,
    ) -> tuple[list[User], int]:
        filters = [User.is_app_user.is_(False)]
        if query:
            filters.append(or_(
                User.email.icontains(query, autoescape=True),
                User.uid.icontains(query, autoescape=True),
            ))
        if is_active is not None:
            filters.append(User.is_active.is_(is_active))

        total = await self.session.scalar(select(func.count()).select_from(User).where(*filters))
        result = await self.session.execute(
            select(User).options(_ADMIN_FIELDS).where(*filters)
            .order_by(User.id.desc()).offset(offset).limit(limit)
        )
        return list(result.scalars()), total

    async def lock_for_status_update(self, user_id: int) -> User | None:
        """在当前事务内锁定并重新读取目标账号，供权限检查与状态变更共用。"""
        return await self.session.scalar(
            select(User).options(_ADMIN_FIELDS).where(User.id == user_id, User.is_app_user.is_(False))
            .with_for_update().execution_options(populate_existing=True)
        )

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
