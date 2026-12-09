"""部署时指定执行后端。只加载被选中的客户端，不在失败后切换执行环境。"""

from backend.configs import config
from backend.sandbox.providers.base import SandboxProvider


def create_provider() -> SandboxProvider:
    if config.sandbox_provider == "docker":
        from .docker.provider import DockerProvider

        return DockerProvider()
    if config.sandbox_provider == "cube":
        if not config.cube_template_id.strip():
            raise RuntimeError("Cube requires CUBE_TEMPLATE_ID")
        from .cube.provider_service import SandboxProviderService

        return SandboxProviderService()
    raise ValueError("Unknown SANDBOX_PROVIDER")
