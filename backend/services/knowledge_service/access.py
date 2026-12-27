"""服务端知识库身份、v2 共享范围和个人库兼容策略。"""

from dataclasses import dataclass

from sqlalchemy import select

from backend.infrastructure.database.models import Department, KnowledgeBase
from backend.services.knowledge_service.repositories.knowledge_repository import effective_identity

DEFAULT_SCOPE = {"access_level": "global", "department_ids": [], "user_uids": []}


@dataclass(frozen=True)
class Principal:
    uid: str
    role: str
    department_id: int | None


async def principal(db, uid):
    row = (await db.execute(effective_identity(uid))).one_or_none()
    if not row:
        raise LookupError("用户不存在或已停用")
    return Principal(uid, row.role, row.department_id)


def _normalize_scope(scope: dict | None) -> dict | None:
    """规范化共享范围并校验其访问级别与成员列表。"""

    if scope is None:
        return None
    if not isinstance(scope, dict):
        raise ValueError("权限范围必须是对象")

    access_level = scope.get("access_level")
    if access_level is not None and not isinstance(access_level, str):
        raise ValueError("资源权限访问级别必须是字符串")
    access_level = access_level or "global"
    if access_level not in {"global", "department", "user"}:
        raise ValueError("无效的资源权限范围")

    if access_level == "global":
        return DEFAULT_SCOPE.copy()
    if access_level == "department":
        members = scope.get("department_ids")
        if not isinstance(members, list) or any(type(value) not in (int, str) for value in members):
            raise ValueError("部门权限成员必须是整数或整数字符串组成的列表")
        department_ids = sorted({int(value) for value in members})
        if not department_ids:
            raise ValueError("部门权限至少需要选择一个部门")
        return {"access_level": access_level, "department_ids": department_ids, "user_uids": []}

    members = scope.get("user_uids")
    if not isinstance(members, list) or any(not isinstance(value, str) for value in members):
        raise ValueError("用户权限成员必须是字符串列表")
    user_uids = sorted({value.strip() for value in members if value.strip()})
    if not user_uids:
        raise ValueError("指定用户权限至少需要选择一个用户")
    return {"access_level": access_level, "department_ids": [], "user_uids": user_uids}


def _validate_manage_scope(read_scope: dict | None, manage_scope: dict | None) -> None:
    """确保管理范围不会超出读取范围。"""

    if not manage_scope:
        return
    if not read_scope:
        raise ValueError("管理范围必须包含在读取范围内")
    if read_scope["access_level"] == "global":
        return

    read_level = read_scope["access_level"]
    manage_level = manage_scope["access_level"]
    if manage_level != read_level:
        raise ValueError("管理范围必须包含在读取范围内")
    if read_level == manage_level == "department":
        if not set(manage_scope["department_ids"]).issubset(read_scope["department_ids"]):
            raise ValueError("管理范围必须包含在读取范围内")
    elif read_level == manage_level == "user":
        if not set(manage_scope["user_uids"]).issubset(read_scope["user_uids"]):
            raise ValueError("管理范围必须包含在读取范围内")


def normalize_share_config(config, actor=None):
    if not isinstance(config, dict) or config.get("version") != 2:
        raise ValueError("知识库共享配置必须使用 version 2")
    for key in ("read_scope", "manage_scope"):
        scope = config.get(key)
        if scope is not None and (not isinstance(scope, dict) or not scope.get("access_level")):
            raise ValueError("请明确选择共享范围")
    read = _normalize_scope(config.get("read_scope"))
    manage = _normalize_scope(config.get("manage_scope"))
    if not read:
        raise ValueError("知识库必须设置读取范围")
    _validate_manage_scope(read, manage)
    if actor:
        if read["access_level"] == "department" and actor.department_id is not None:
            read["department_ids"] = sorted({*read["department_ids"], actor.department_id})
        elif read["access_level"] == "user":
            read["user_uids"] = sorted({*read["user_uids"], actor.uid})
    return {"version": 2, "read_scope": read, "manage_scope": manage}


def department_references(config):
    """汇总同一库在读取和管理范围内引用的部门，保留停用引用。"""
    ids = set()
    if isinstance(config, dict):
        for key in ("read_scope", "manage_scope"):
            scope = config.get(key)
            if isinstance(scope, dict) and scope.get("access_level") == "department":
                ids.update(_normalize_scope(scope)["department_ids"])
    return ids


async def validate_departments(db, config):
    """共享写入与部门删除、停用通过同一部门行锁串行化。"""
    ids = department_references(config)
    if not ids:
        return
    if min(ids) < 1 or max(ids) > 2_147_483_647:
        raise ValueError("无效的部门编号")
    active = await db.scalars(
        select(Department.id).where(Department.id.in_(ids), Department.is_active.is_(True))
        .order_by(Department.id).with_for_update(read=True)
    )
    if set(active) != ids:
        raise ValueError("共享范围中存在已停用或不存在的部门")


def matches(actor, scope):
    return bool(scope and (scope["access_level"] == "global" or actor.uid in scope["user_uids"] or actor.department_id in scope["department_ids"]))


def permission(actor, base):
    if actor.role == "superadmin":
        return "manage"
    if base.uid == actor.uid and (actor.role == "admin" or not base.settings.get("_managed")):
        return "manage"
    try:
        config = normalize_share_config(base.settings.get("_share"))
    except ValueError:
        return None
    if not matches(actor, config["read_scope"]):
        return None
    if actor.role == "admin" and matches(actor, config["manage_scope"]):
        return "manage"
    return "read"


async def authorize(db, uid, kb_id, *, manage=False, lock=False):
    query = select(KnowledgeBase).where(KnowledgeBase.kb_id == kb_id).execution_options(populate_existing=True)
    base = await db.scalar(query.with_for_update() if lock else query)
    actor = await principal(db, uid)
    level = permission(actor, base) if base else None
    if not level:
        raise LookupError("知识库不存在")
    if manage and level != "manage":
        raise PermissionError("需要知识库管理权限")
    return base, actor, level
