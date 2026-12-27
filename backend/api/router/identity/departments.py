"""部门和成员管理仅限站点管理员。知识管理员只能读取可授权目录。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.api.dependencies.auth import AdminUser
from backend.api.dependencies.knowledge import Database, require_admin
from backend.infrastructure.database.models import Department
from backend.services.identity_service import departments

from .auth import AuthRoute
from .schemas import (
    DepartmentCreate,
    DepartmentDetails,
    DepartmentGrant,
    DepartmentMembers,
    DepartmentOption,
    DepartmentStatus,
    DepartmentSummary,
)


class DepartmentRoute(AuthRoute):
    """复用认证表单的密码保护，提交失败由请求事务回滚。"""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except departments.DepartmentConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except IntegrityError:
                raise HTTPException(409, "部门名称或管理员邮箱已被使用") from None
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc

        return handle


router = APIRouter(tags=["departments"])
admin = APIRouter(prefix="/admin/departments", route_class=DepartmentRoute)
ObjectId = Annotated[int, Path(ge=1, le=2_147_483_647)]
MEMBER = "/{department_id}/members/{user_id}"


@router.get("/knowledge/departments", dependencies=[Depends(require_admin)])
async def options(db: Database) -> list[DepartmentOption]:
    rows = await db.execute(select(Department.id, Department.name).where(
        Department.is_active.is_(True)
    ).order_by(Department.name))
    return [DepartmentOption.model_validate(row) for row in rows]


@admin.get("")
async def directory(user: AdminUser, db: Database) -> list[DepartmentSummary]:
    return await departments.directory(db)


@admin.post("", status_code=201)
async def create(user: AdminUser, payload: DepartmentCreate, db: Database) -> DepartmentOption:
    row = await departments.create(
        db, name=payload.name, description=payload.description, email=str(payload.admin_email).lower(),
        password=payload.admin_password.get_secret_value() if payload.admin_password else None,
    )
    return DepartmentOption.model_validate(row)


@admin.put("/{department_id}", status_code=204)
async def update(user: AdminUser, department_id: ObjectId, payload: DepartmentDetails, db: Database):
    await departments.update(db, department_id, name=payload.name, description=payload.description)


@admin.patch("/{department_id}", status_code=204)
async def set_active(user: AdminUser, department_id: ObjectId, payload: DepartmentStatus, db: Database):
    await departments.set_active(db, department_id, payload.is_active)


@admin.delete("/{department_id}", status_code=204)
async def delete(user: AdminUser, department_id: ObjectId, db: Database):
    await departments.delete(db, department_id)


@admin.get("/{department_id}/members")
async def members(
    user: AdminUser, department_id: ObjectId, db: Database, available: bool = False,
    q: str = Query("", max_length=255, pattern=r"^[^\x00]*$"),
    page: int = Query(1, ge=1, le=2_147_483_647), page_size: int = Query(20, ge=1, le=100),
) -> DepartmentMembers:
    return await departments.members(
        db, department_id, available=available, query=q.strip(), page=page, page_size=page_size,
    )


@admin.post(MEMBER, status_code=204)
async def add_member(user: AdminUser, department_id: ObjectId, user_id: ObjectId, payload: DepartmentGrant, db: Database):
    await departments.change_member(db, department_id, user_id, action="add", admin=payload.is_department_admin)


@admin.patch(MEMBER, status_code=204)
async def grant(user: AdminUser, department_id: ObjectId, user_id: ObjectId, payload: DepartmentGrant, db: Database):
    await departments.change_member(db, department_id, user_id, action="grant", admin=payload.is_department_admin)


@admin.delete(MEMBER, status_code=204)
async def remove_member(user: AdminUser, department_id: ObjectId, user_id: ObjectId, db: Database):
    await departments.change_member(db, department_id, user_id, action="remove")


router.include_router(admin)
