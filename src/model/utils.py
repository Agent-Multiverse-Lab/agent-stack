"""模型供应商 API Key 引用解析。"""

import os
import re

from src.configs import config as sys_config

_ENV_VAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def resolve_provider_api_key(value: str) -> str:
    """解析已声明的环境变量或配置引用，其他值按明文密钥使用。"""
    if not value:
        return ""
    if _ENV_VAR_NAME.fullmatch(value):
        if value in os.environ:
            return os.environ[value].strip()
        configured = getattr(sys_config, value.lower(), None)
        if isinstance(configured, str):
            return configured.strip()
    return value


__all__ = ["resolve_provider_api_key"]
