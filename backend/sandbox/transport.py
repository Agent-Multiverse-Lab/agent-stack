"""短期 ARQ 请求和回执。只有命令编号进入任务参数和 ARQ 日志。"""

import asyncio
import base64
import hashlib
import json
from contextvars import ContextVar
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from backend.configs import config

# 仅由领取 Run 的 Worker 设置，运行身份不来自 Agent 配置或模型参数。
run_owner: ContextVar[str] = ContextVar("sandbox_run_owner", default="")
run_environment: ContextVar[tuple[str, dict[str, str]] | None] = ContextVar("sandbox_run_environment", default=None)
QUEUE_SECONDS = 30
SETUP_SECONDS = 90
RESULT_SECONDS = 60
MAX_OUTPUT_BYTES = 100_000


class ExecutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    command_id: str = Field(pattern="^[a-f0-9]{32}$")
    run_id: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    uid: str
    thread_id: str
    command: str = Field(min_length=1)
    timeout: int = Field(gt=0)
    skill_dir: str
    skill_view: bool = False
    environment: dict[str, str] = Field(default_factory=dict, repr=False)


class EnvironmentProbe(BaseModel):
    """验证请求不接受命令、目录、角色或 Run 参数。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["environment"]
    command_id: str = Field(pattern="^[a-f0-9]{32}$")
    uid: str
    environment: dict[str, str] = Field(min_length=1, repr=False)
    timeout: Literal[15] = 15


sandbox_request = TypeAdapter(ExecutionRequest | EnvironmentProbe)


def codec() -> Fernet:
    secret = config.sandbox_service_secret.get_secret_value()
    if len(secret.strip()) < 32:
        raise ValueError("SANDBOX_SERVICE_SECRET must contain at least 32 characters")
    if not config.sandbox_queue_name.strip() or config.sandbox_queue_name == config.arq_queue_name:
        raise ValueError("Sandbox Service requires a dedicated ARQ queue")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def serialize(data: dict) -> bytes:
    """使用带认证的 JSON，避免沙箱服务从 Redis 反序列化任意 Python 对象。"""
    if data.get("s") is False:
        data = {**data, "r": "Sandbox job failed"}
    return codec().encrypt(json.dumps(data, ensure_ascii=False).encode())


def deserialize(payload: bytes) -> dict:
    return json.loads(codec().decrypt(payload))


def request_key(command_id: str) -> str:
    return f"sandbox:request:{command_id}"


async def discard_request(redis, key: str) -> None:
    """取消等待或准备失败时撤销尚未执行的请求。Redis 不可用时由 TTL 回收。"""
    try:
        async with asyncio.timeout(1):
            await redis.delete(key)
    except Exception:
        pass
