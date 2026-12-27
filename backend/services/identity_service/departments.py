"""部门目录和成员归属。站点权限由管理路由验证，部门只能授予知识管理员。"""

from collections import Counter
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import Department, KnowledgeBase, KnowledgeIdentity, User
from backend.services.identity_service.auth import hash_password, is_admin_user
from backend.services.identity_service.repository import UserRepository
from backend.services.knowledge_service.access import department_references


class DepartmentConflict(Exception):
    """成员、共享范围或部门状态与写入冲突。"""


async def _references(db: AsyncSession) -> Counter[int]:
    """仅投影共享配置，同一库引用多次只计一次。"""
    share = KnowledgeBase.settings["_share"]
    configs = await db.scalars(select(share).where(or_(
        share["read_scope"]["access_level"].as_string() == "department",
        share["manage_scope"]["access_level"].as_string() == "department",
    )))
    counts = Counter()
    for config in configs:
        counts.update(department_references(config))
    return counts


async def directory(db: AsyncSession) -> list[dict]:
    counts = await _references(db)
    rows = await db.execute(
        select(Department, func.count(KnowledgeIdentity.uid))
        .outerjoin(KnowledgeIdentity, KnowledgeIdentity.department_id == Department.id)
        .group_by(Department.id).order_by(Department.id)
    )
    return [
        dict(id=row.id, name=row.name, description=row.description, is_active=row.is_active,
             created_at=row.created_at, user_count=members, knowledge_count=counts[row.id])
        for row, members in rows
    ]


async def _department(db, department_id: int, *, lock: bool = True) -> Department:
    statement = select(Department).where(Department.id == department_id)
    row = await db.scalar(statement.with_for_update() if lock else statement)
    if row is None:
        raise LookupError("部门不存在")
    return row


async def create(db, *, name: str, description: str, email: str, password: str | None) -> Department:
    """首位管理员来自现有未分配账号或同一事务中新建的邮箱账号。"""
    department = Department(name=name, description=description)
    db.add(department)
    await db.flush()
    if password is not None:
        if not password.strip():
            raise ValueError("密码不能为空白")
        if is_admin_user(User(email=email)):
            raise DepartmentConflict("不可使用系统管理员邮箱创建账号")
        user = await UserRepository(db).create(email=email, password_hash=hash_password(password))
    else:
        user_id = await db.scalar(select(User.id).where(User.email == email))
        if user_id is None:
            raise LookupError("未找到此邮箱对应的账号")
        user = await UserRepository(db).lock_for_status_update(user_id)
    await _assign(db, department, user, admin=True)
    await db.commit()
    return department


async def update(db, department_id: int, *, name: str, description: str) -> None:
    row = await _department(db, department_id)
    row.name = name
    row.description = description
    await db.commit()


async def set_active(db, department_id: int, active: bool) -> None:
    row = await _department(db, department_id)
    row.is_active = active
    await db.commit()


async def delete(db, department_id: int) -> None:
    row = await _department(db, department_id)
    if row.id == 1:
        raise DepartmentConflict("默认部门不能删除")
    if await db.scalar(select(KnowledgeIdentity.uid).where(KnowledgeIdentity.department_id == row.id).limit(1)) is not None:
        raise DepartmentConflict("请先移除部门中的所有成员")
    if (await _references(db))[row.id]:
        raise DepartmentConflict("请先从知识库读取和管理范围中移除此部门")
    await db.delete(row)
    await db.commit()


async def members(db, department_id: int, *, available: bool, query: str, page: int, page_size: int) -> dict:
    """成员包括停用账号。待加入名单只含未分配且启用的账号。"""
    await _department(db, department_id, lock=False)
    stmt = select(
        User.id, User.uid, User.email, User.is_active,
        func.coalesce(KnowledgeIdentity.is_department_admin, False).label("is_department_admin"),
        func.coalesce(KnowledgeIdentity.role, "user").label("knowledge_role"),
    ).outerjoin(KnowledgeIdentity, User.uid == KnowledgeIdentity.uid)
    if available:
        stmt = stmt.where(KnowledgeIdentity.department_id.is_(None), User.is_active.is_(True))
    else:
        stmt = stmt.where(KnowledgeIdentity.department_id == department_id)
    if query:
        stmt = stmt.where(or_(User.email.icontains(query, autoescape=True), User.uid.icontains(query, autoescape=True)))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    result = await db.execute(stmt.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return {"items": result.mappings().all(), "total": total}


async def _assign(db, department: Department, user: User | None, *, admin: bool) -> None:
    if user is None:
        raise LookupError("账号不存在")
    if not department.is_active or not user.is_active:
        raise DepartmentConflict("请先启用部门和账号")
    identity = await db.get(KnowledgeIdentity, user.uid)
    if not identity:
        identity = KnowledgeIdentity(uid=user.uid)
        db.add(identity)
    if identity.department_id is not None:
        raise DepartmentConflict("此账号已加入部门，请先从原部门移除")
    identity.department_id = department.id
    identity.is_department_admin = admin


async def change_member(
    db, department_id: int, user_id: int, *, action: Literal["add", "remove", "grant"], admin: bool = False,
) -> None:
    """锁住目标账号，避免并发加入两个部门。移除时保留独立知识角色。"""
    department = await _department(db, department_id)
    user = await UserRepository(db).lock_for_status_update(user_id)
    if action == "add":
        await _assign(db, department, user, admin=admin)
    else:
        identity = await db.get(KnowledgeIdentity, user.uid) if user else None
        if not identity or identity.department_id != department.id:
            raise LookupError("该成员不属于此部门")
        if action == "remove":
            identity.department_id = None
            identity.is_department_admin = False
        else:
            if admin and (not department.is_active or not user.is_active):
                raise DepartmentConflict("请先启用部门和账号")
            identity.is_department_admin = admin
    await db.commit()
