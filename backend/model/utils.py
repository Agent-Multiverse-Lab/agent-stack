"""读取模型供应商的明文密钥或环境变量配置。"""

from backend.configs import config as sys_config


def resolve_provider_api_key(api_key: str | None = "", api_key_env: str = "") -> str:
    """优先使用明文密钥，否则读取内置供应商的固定配置。"""
    if api_key:
        return api_key
    if not api_key_env:
        return ""
    return getattr(sys_config, api_key_env.lower(), "").strip()


__all__ = ["resolve_provider_api_key"]
