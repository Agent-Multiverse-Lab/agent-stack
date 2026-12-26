from .logger import logger

__all__ = [
    "logger",
    "create_access_token",
    "get_current_user",
    "hash_password",
    "verify_password",
    "verify_required_auth_settings",
]


def __getattr__(name: str):
    """Load the public auth helpers only when requested by a caller."""
    if name == "get_current_user":
        from backend.api.dependencies.auth import get_current_user

        return get_current_user
    if name in __all__:
        from importlib import import_module

        return getattr(import_module(".auth", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
