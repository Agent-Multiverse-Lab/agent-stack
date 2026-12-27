"""个人命令环境的读取与替换。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.credential_types import credential_cipher
from backend.infrastructure.database.models import AgentEnvironment, User
from backend.sandbox.environment import validate_environment


class EncryptionUnavailable(Exception):
    """当前部署无法安全保存变量。"""


class EnvironmentChanged(Exception):
    """页面基于旧版本编辑或验证。"""


async def read_environment(db: AsyncSession, uid: str) -> AgentEnvironment:
    """未配置时返回无须写入的空版本。"""
    row = await db.get(AgentEnvironment, uid, populate_existing=True)
    return row or AgentEnvironment(uid=uid, revision=0, variables={})


async def replace_environment(db: AsyncSession, uid: str, revision: int, changes: dict[str, str | None]) -> AgentEnvironment:
    """锁定用户以串行化首次创建。省略的键删除，null 仅保留已有值。"""
    owner = await db.scalar(select(User.uid).where(User.uid == uid, User.is_active.is_(True)).with_for_update())
    if owner is None:
        raise PermissionError("账户不可用")
    row = await read_environment(db, uid)
    if row.revision != revision:
        raise EnvironmentChanged
    values = {}
    for name, value in changes.items():
        if value is None:
            if name not in row.variables:
                raise ValueError("只能保留已保存的变量")
            value = row.variables[name]
        values[name] = value
    validate_environment(values)
    if row.variables != values:
        # 进入 ORM flush 前拒绝缺失的密钥，避免 StatementError 包含未加密的绑定参数。
        if values:
            try:
                credential_cipher()
            except RuntimeError as exc:
                raise EncryptionUnavailable from exc
        row.variables = values
        row.revision += 1
        db.add(row)
    return row
