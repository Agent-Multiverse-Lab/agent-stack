"""应用所有者管理与调用身份解析。密钥不进入登录认证链。"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import AgentInputReceipt, ApiApplication, AppEndUser, AppKey, User
from backend.services.agent_service.repositories import AgentRepository
from backend.services.model_service import get_enabled_model

KEY_PREFIX = "am_app_"


class AppConflict(Exception):
    """标识冲突或密钥状态已改变。"""


def _valid_key():
    return AppKey.revoked_at.is_(None) & or_(AppKey.expires_at.is_(None), AppKey.expires_at > func.now())


async def overview(db: AsyncSession, owner: str) -> list[dict]:
    """分开汇总密钥和输入，避免多把密钥放大用户用量。"""
    apps = (await db.execute(
        select(ApiApplication).where(ApiApplication.owner_uid == owner)
        .order_by(ApiApplication.created_at.desc(), ApiApplication.id)
    )).scalars()
    items = {
        app.id: {
            "id": app.id, "name": app.name, "enabled": app.enabled, "agent_id": app.agent_id,
            "model_spec": app.model_spec, "keys": [], "users": [], "input_count": 0,
        }
        for app in apps
    }
    if not items:
        return []
    keys = await db.execute(
        select(AppKey.app_id, AppKey.id, AppKey.name, AppKey.suffix, AppKey.created_at,
               AppKey.expires_at, AppKey.revoked_at, _valid_key().label("valid"))
        .where(AppKey.app_id.in_(items)).order_by(AppKey.created_at.desc(), AppKey.id)
    )
    for key in keys.mappings():
        items[key["app_id"]]["keys"].append(dict(key))
    # 委派也会创建执行请求，只有终端用户提交文本才产生 message 回执。
    for member, count in await db.execute(
        select(AppEndUser, func.count(AgentInputReceipt.input_id))
        .outerjoin(AgentInputReceipt, (AgentInputReceipt.uid == AppEndUser.uid) & (AgentInputReceipt.event_type == "message"))
        .where(AppEndUser.app_id.in_(items)).group_by(AppEndUser.id).order_by(AppEndUser.id.desc())
    ):
        app = items[member.app_id]
        app["users"].append({
            "id": member.id, "external_id": member.external_id, "enabled": member.enabled,
            "created_at": member.created_at, "input_count": count,
        })
        app["input_count"] += count
    return list(items.values())


async def create_app(db: AsyncSession, owner: str, name: str, agent_id: str, model_spec: str) -> str:
    """绑定公开角色及启用的聊天模型，外部调用不能改写绑定。"""
    if not await AgentRepository(db).get_by_slug_for_run_type(agent_id):
        raise ValueError("请选择已启用的公开智能体")
    model = await get_enabled_model(db, model_spec, category="chat")
    app = ApiApplication(owner_uid=owner, name=name, agent_id=agent_id, model_spec=model.model_ref)
    db.add(app)
    await _save_app(db)
    return app.id


async def _save_app(db: AsyncSession) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppConflict("已存在同名应用") from exc


async def owned_app(db: AsyncSession, owner: str, app_id: str) -> ApiApplication:
    """同一应用的管理写入按行锁串行化，轮换时只有一个请求能消费旧密钥。"""
    app = await db.scalar(select(ApiApplication).where(
        ApiApplication.id == app_id, ApiApplication.owner_uid == owner,
    ).with_for_update())
    if not app:
        raise LookupError("应用不存在")
    return app


async def update_app(db: AsyncSession, app: ApiApplication, name: str | None, enabled: bool | None) -> None:
    if name is not None:
        app.name = name
    if enabled is not None:
        app.enabled = enabled
    await _save_app(db)


async def register_user(db: AsyncSession, app: ApiApplication, external_id: str) -> None:
    if await db.scalar(select(AppEndUser.id).where(
        AppEndUser.app_id == app.id, AppEndUser.external_id == external_id,
    )):
        raise AppConflict("终端用户已登记，请检查启用状态")
    # Worker 按 UID 读取 User。映射只由应用管理入口创建，既没有登录邮箱也没有可验证的口令。
    uid = str(uuid4())
    db.add(User(uid=uid, email=f"app-user:{uid}", password_hash="!", is_app_user=True, is_active=False))
    await db.flush()
    db.add(AppEndUser(app_id=app.id, external_id=external_id, uid=uid))
    await db.commit()


async def set_user_enabled(db: AsyncSession, app: ApiApplication, member_id: int, enabled: bool) -> None:
    member = await db.scalar(select(AppEndUser).where(AppEndUser.app_id == app.id, AppEndUser.id == member_id))
    if not member:
        raise LookupError("终端用户不存在")
    member.enabled = enabled
    await db.commit()


async def issue_key(
    db: AsyncSession, app: ApiApplication, name: str, *, days: int | None = None, replace_id: str | None = None,
) -> dict:
    if not app.enabled:
        raise AppConflict("请先启用应用")
    now = datetime.now(UTC)
    expires_at = now + timedelta(days=days) if days else None
    if replace_id:
        previous = await _get_key(db, app.id, replace_id, valid_only=True)
        previous.revoked_at = now
        name, expires_at = previous.name, previous.expires_at
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    key = AppKey(
        app_id=app.id, name=name, expires_at=expires_at,
        digest=hashlib.sha256(secret.encode()).hexdigest(), suffix=secret[-6:],
    )
    db.add(key)
    await db.commit()
    return {"id": key.id, "secret": secret}


async def revoke_key(db: AsyncSession, app: ApiApplication, key_id: str) -> None:
    key = await _get_key(db, app.id, key_id)
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
        await db.commit()


async def _get_key(db: AsyncSession, app_id: str, key_id: str, *, valid_only: bool = False) -> AppKey:
    query = select(AppKey).where(AppKey.app_id == app_id, AppKey.id == key_id)
    if valid_only:
        query = query.where(_valid_key())
    key = await db.scalar(query)
    if key is None:
        raise LookupError("密钥不存在或已失效")
    return key


async def resolve_call(db: AsyncSession, secret: str, external_id: str) -> tuple[ApiApplication, User] | None:
    """按当前有效的密钥确定应用，只承认该应用已登记且启用的终端用户。"""
    owner = aliased(User)
    row = (await db.execute(
        select(ApiApplication, User)
        .join(AppKey, AppKey.app_id == ApiApplication.id)
        .join(owner, owner.uid == ApiApplication.owner_uid)
        .join(AppEndUser, AppEndUser.app_id == ApiApplication.id)
        .join(User, User.uid == AppEndUser.uid)
        .where(
            AppKey.digest == hashlib.sha256(secret.encode()).hexdigest(), _valid_key(),
            ApiApplication.enabled.is_(True), owner.is_active.is_(True), owner.is_app_user.is_(False),
            AppEndUser.external_id == external_id, AppEndUser.enabled.is_(True),
            User.is_app_user.is_(True), User.is_active.is_(False),
        )
    )).one_or_none()
    return (row[0], row[1]) if row else None
