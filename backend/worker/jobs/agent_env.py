"""只让持有沙箱通道凭据的 Worker 发起配置探测。"""

from uuid import uuid4

from sqlalchemy import select

from backend.infrastructure.database import User, get_session_maker
from backend.sandbox.client import submit
from backend.sandbox.environment import validate_environment
from backend.sandbox.transport import EnvironmentProbe
from backend.services.agent_service.repositories.agent_env import read_environment


async def probe_agent_environment(ctx: dict, uid: str, revision: int) -> dict[str, bool] | None:
    """普通 ARQ 只传用户标识和版本，密钥只进入加密沙箱请求。"""
    async with get_session_maker()() as db:
        if not await db.scalar(select(User.is_active).where(User.uid == uid)):
            return None
        saved = await read_environment(db, uid)
        if saved.revision != revision or not saved.variables:
            return None
        validate_environment(saved.variables)
        request = EnvironmentProbe(kind="environment", command_id=uuid4().hex, uid=uid, environment=saved.variables)
    result = await submit(request)
    return result.get("matches")
