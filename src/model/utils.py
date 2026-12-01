"""读取模型供应商的明文密钥或环境变量配置。"""

import os

from src.configs import config as sys_config


def resolve_provider_api_key(api_key: str | None = "", api_key_env: str = "") -> str:
    """优先使用明文密钥，否则读取指定环境变量或项目配置。"""
    if api_key:
        return api_key
    if not api_key_env:
        return ""
    value = os.environ.get(api_key_env)
    if value is None:
        value = getattr(sys_config, api_key_env.lower(), "")
    return value.strip()


__all__ = ["resolve_provider_api_key"]
