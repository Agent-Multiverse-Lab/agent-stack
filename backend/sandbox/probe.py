"""沙箱只运行固定检查脚本。原始命令输出和散列均不进入验证回执。"""

import asyncio
import hashlib
import json
import secrets
import shlex
from contextlib import nullcontext

from backend.configs import config
from backend.sandbox.environment import validate_environment
from backend.sandbox.transport import EnvironmentProbe
from backend.services.workspace_service.paths import skill_view_path


async def probe_environment(request: EnvironmentProbe, provider, locks) -> dict:
    """在一次新命令内按随机挑战核对保存值，缺失和空字符串分别处理。"""
    env = request.environment
    validate_environment(env)
    salt = secrets.token_hex(16)
    code = f"""import hashlib, json, os
keys = {list(env)!r}
salt = {salt!r}.encode()
print(json.dumps([hashlib.sha256(salt + os.environb[k.encode()]).hexdigest() if k in os.environ else None for k in keys]))
"""
    command = "python3 -I -c " + shlex.quote(code)
    timeout = min(request.timeout, config.sandbox_execute_timeout_seconds)
    if config.sandbox_provider == "docker":
        result = await provider.probe(request.command_id, command, timeout, env)
    else:
        async with (
            locks.setdefault(request.uid, asyncio.Lock()),
            provider.prepare(
                request.uid,
                "env-probe",
                run_id=request.command_id,
                skill_root=skill_view_path(request.uid, "env-probe"),
                command=command,
                environment=env,
                timeout=timeout,
            ) as start,
        ):
            result = await start(nullcontext())
    if result.exit_code != 0 or result.truncated:
        raise RuntimeError("Environment probe failed")
    actual = json.loads(result.output)
    if not isinstance(actual, list) or len(actual) != len(env):
        raise ValueError("Invalid environment probe response")
    matches = {}
    for (key, value), digest in zip(env.items(), actual, strict=True):
        matches[key] = digest == hashlib.sha256(salt.encode() + value.encode()).hexdigest()
    return {"command_id": request.command_id, "matches": matches}
