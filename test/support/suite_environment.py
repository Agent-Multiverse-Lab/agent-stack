"""在导入 backend 和收集测试之前隔离进程环境。"""

import os
import sys

from dotenv import dotenv_values

from test import PROJECT_ROOT

TEST_ENV = PROJECT_ROOT / "test/.env.test"
DATABASE = {"SANDBOX_TEST_POSTGRES_URL", "SANDBOX_TEST_REDIS_URL"}
MINIO = {"SANDBOX_TEST_MINIO_PORT", "SANDBOX_TEST_MINIO_USER", "SANDBOX_TEST_MINIO_PASSWORD"}
OCR = {"RUN_KNOWLEDGE_OCR_TEST"}
LANGFUSE = {"TEST_LANGFUSE_BASE_URL", "TEST_LANGFUSE_PUBLIC_KEY", "TEST_LANGFUSE_SECRET_KEY"}
INPUTS = {
    "unit": OCR,
    "offline": OCR,
    "direct": OCR,
    "performance": {"PERF_WORKERS", "PERF_USERS", "PERF_ROUNDS"},
    "browser": {"PLAYWRIGHT_BROWSERS_PATH"},
    "provider": {"TEST_PROVIDER_BASE_URL", "TEST_PROVIDER_MODEL", "TEST_PROVIDER_API_KEY"},
    "e2e": {"AGENT_STACK_SMOKE_BASE_URL", "AGENT_STACK_SMOKE_TOKEN", "AGENT_STACK_SMOKE_MODEL_SPEC"} | LANGFUSE,
    "e2e-api": LANGFUSE,
    "vision": {"VISION_TEST_URLS", "VISION_TEST_IMAGE"},
}
SERVICE_SUITES = {"services", "integration", "storage", "e2e-api", "performance", "browser", "provider"}

SYSTEM = {
    "PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR", "LD_LIBRARY_PATH", "PYTHONDONTWRITEBYTECODE",
    "VIRTUAL_ENV", "UV_CACHE_DIR", "CI", "COVERAGE_FILE", "TEST_REPORT_DIR",
}
DOCKER = {"DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "SANDBOX_DOCKER_SOCKET"}
STORAGE = {
    "MILVUS_URI", "MILVUS_TOKEN", "NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD",
    "MINIO_ENDPOINT", "MINIO_SECURE", "MINIO_ACCESS_KEY", "MINIO_SECRET_KEY",
    "KNOWLEDGE_TEST_EMBEDDING_URL", "KNOWLEDGE_TEST_EMBEDDING_MODEL", "KNOWLEDGE_TEST_CHAT_URL", "KNOWLEDGE_TEST_CHAT_MODEL",
}


def with_test_defaults(suite, source, path=TEST_ENV, *, script="test_backend.sh"):
    """只补充本组缺少的变量，空的进程变量也有效。自动服务由脚本提供连接。"""
    if source.get("AGENT_STACK_TEST_ENV_LOADED") == "1" or not path.is_file():
        return source
    values = dotenv_values(path, interpolate=False)
    keys = set(INPUTS.get(suite, ()))
    if script == "test_storage.sh":
        keys = DATABASE
    elif script == "test_backend.sh" and suite in SERVICE_SUITES:
        keys.update(DATABASE, MINIO)
        if suite == "storage":
            keys.update(STORAGE)
        elif suite in {"services", "integration"}:
            keys.add("RUN_KNOWLEDGE_STORAGE_TEST")
            if source.get("RUN_KNOWLEDGE_STORAGE_TEST", values.get("RUN_KNOWLEDGE_STORAGE_TEST")) == "1":
                keys.update(STORAGE)
    defaults = {key: value for key, value in values.items() if key in keys and value is not None}
    return {**defaults, **source}


def load_backend_settings():
    """只在首次导入配置时去掉默认 .env，保留用例显式指定的临时文件。"""
    from unittest.mock import patch

    from pydantic_settings import SettingsConfigDict

    def without_project_env(**options):
        if options.get("env_file") == str(PROJECT_ROOT / ".env"):
            options["env_file"] = None
        return SettingsConfigDict(**options)

    # Pydantic 会直接解析文件，不受 PYTHON_DOTENV_DISABLED 控制。
    with patch("pydantic_settings.SettingsConfigDict", without_project_env):
        from backend.configs.config import Config, MilvusConfig, Neo4jConfig

    if any(cls.model_config.get("env_file") for cls in (Config, MilvusConfig, Neo4jConfig)):
        raise RuntimeError("后端配置必须在测试环境隔离完成后首次导入")


def _run_script():
    # 先补全脚本的必填项。只解析一次，后续入口不能重新引入自动模式已清掉的连接。
    script, *args = sys.argv[1:]
    if script not in {"test_backend.sh", "test_isolated.sh", "test_storage.sh"}:
        raise SystemExit(2)
    env = with_test_defaults(args[0] if args else "", os.environ, script=script)
    target = PROJECT_ROOT / ".github/workflows/scripts" / script
    os.execvpe("bash", ["bash", str(target), *args], {**env, "AGENT_STACK_TEST_ENV_LOADED": "1"})


def environment(suite, source, directory):
    keep = SYSTEM.union(INPUTS.get(suite, ()))
    env = {
        "PYTHON_DOTENV_DISABLED": "1",
        "FASTMCP_ENV_FILE": os.devnull,
        "SAVE_DIR": directory,
        "HF_HUB_OFFLINE": "1",
        "TAVILY_API_KEY": "offline-test",
        "CUBE_API_URL": "http://127.0.0.1:1",
        "CUBE_MASTER_URL": "http://127.0.0.1:1",
        "CUBE_PROXY_NODE_IP": "127.0.0.1",
        "CUBE_PROXY_PORT_HTTP": "1",
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "NO_PROXY": "127.0.0.1,localhost,::1",
    }
    service_suite = suite in {"services", "integration"}
    if suite not in {"unit", "offline", "e2e", "vision"}:
        keep.update(DOCKER)
        keep.update(MINIO)
        pg = source.get("SANDBOX_TEST_POSTGRES_URL")
        redis = source.get("SANDBOX_TEST_REDIS_URL")
        if pg:
            env.update(
                DATABASE_URL=pg, SANDBOX_TEST_POSTGRES_URL=pg,
                LANGGRAPH_DATABASE_URL=pg.replace("postgresql+asyncpg:", "postgresql:", 1),
                AGENT_STACK_SCHEMA_TEST_POSTGRES_URL=pg.replace("postgresql+asyncpg:", "postgresql+psycopg:", 1),
            )
        if redis:
            env.update(REDIS_URL=redis, SANDBOX_TEST_REDIS_URL=redis)
    if service_suite:
        env.update(RUN_DOCKER_SANDBOX_TEST="1", RUN_MIGRATION_TEST="1", RUN_REQUEST_DISPATCH_TEST="1")
    if suite == "direct":
        # 直接指定用例时保留显式测试开关，不通过普通开发配置推断连接。
        keep.update({"RUN_DOCKER_SANDBOX_TEST", "RUN_MIGRATION_TEST", "RUN_REQUEST_DISPATCH_TEST"})
    if suite == "storage" or ((service_suite or suite == "direct") and source.get("RUN_KNOWLEDGE_STORAGE_TEST") == "1"):
        keep.update(STORAGE)
        env["RUN_KNOWLEDGE_STORAGE_TEST"] = "1"
    if suite == "direct":
        keep.update(INPUTS["performance"], INPUTS["browser"])
    env.update({key: source[key] for key in keep if key in source})
    return env


if __name__ == "__main__":
    _run_script()
