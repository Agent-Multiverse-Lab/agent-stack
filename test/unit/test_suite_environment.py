"""在启动容器或导入应用前检查测试环境边界。"""

import os
import subprocess
import sys

import pytest
import yaml

from test import PROJECT_ROOT
from test.support.suite_environment import environment, with_test_defaults

SCRIPTS = PROJECT_ROOT / ".github/workflows/scripts"
TEST_DB = "postgresql+asyncpg://ci@127.0.0.1:35781/agent_test"
TEST_REDIS = "redis://127.0.0.1:35782/1"


def _source():
    return {
        "SANDBOX_TEST_POSTGRES_URL": TEST_DB, "SANDBOX_TEST_REDIS_URL": TEST_REDIS,
        "DATABASE_URL": "business", "REDIS_URL": "business", "LANGGRAPH_DATABASE_URL": "business",
        "TASK_TEST_POSTGRES_URL": "business", "AGENT_STACK_SCHEMA_TEST_POSTGRES_URL": "business",
        "DEFAULT_CHAT_MODEL": "business", "OPENAI_API_KEY": "business", "MCP_SERVERS": "business",
        "NEO4J_URI": "business", "MILVUS_DB_NAME": "business", "MINIO_ACCESS_KEY": "business",
        "ARQ_QUEUE_NAME": "business", "SAVE_DIR": "business", "JWT_SECRET": "business",
        "VISION_TEST_URLS": "local-probe", "TEST_PROVIDER_API_KEY": "real-provider", "AGENT_STACK_SMOKE_TOKEN": "deployed-only",
        "LANGFUSE_PUBLIC_KEY": "business", "LANGFUSE_SECRET_KEY": "business", "LANGFUSE_TRACING_ENABLED": "true",
        "TEST_LANGFUSE_SECRET_KEY": "test-project",
    }


@pytest.mark.parametrize("suite", ["unit", "offline", "direct", "e2e", "services", "integration", "e2e-api", "performance", "browser", "provider"])
def test_each_suite_inherits_only_its_inputs(suite):
    env = environment(suite, _source(), "/tmp/test-save")
    assert env["SAVE_DIR"] == "/tmp/test-save"
    assert "business" not in env.values()
    assert "VISION_TEST_URLS" not in env
    assert ("TEST_PROVIDER_API_KEY" in env) == (suite == "provider")
    assert ("AGENT_STACK_SMOKE_TOKEN" in env) == (suite == "e2e")
    assert "LANGFUSE_TRACING_ENABLED" not in env
    assert ("TEST_LANGFUSE_SECRET_KEY" in env) == (suite in {"e2e", "e2e-api"})
    if suite in {"unit", "offline", "e2e"}:
        assert "DATABASE_URL" not in env and env["REDIS_URL"] == "redis://127.0.0.1:1/0"
    else:
        assert env["REDIS_URL"] == TEST_REDIS and env["DATABASE_URL"] == TEST_DB
        assert env["LANGGRAPH_DATABASE_URL"] == TEST_DB.replace("+asyncpg", "")
    if suite in {"services", "integration"}:
        assert env["AGENT_STACK_SCHEMA_TEST_POSTGRES_URL"] == TEST_DB.replace("asyncpg", "psycopg")


def test_vision_endpoints_are_only_loaded_for_the_vision_probe():
    env = environment("vision", _source(), "/tmp/test-save")
    assert env["VISION_TEST_URLS"] == "local-probe"
    assert "TEST_PROVIDER_API_KEY" not in env and "AGENT_STACK_SMOKE_TOKEN" not in env


def test_storage_does_not_import_nested_settings_or_live_secrets():
    source = dict(_source(), MILVUS_URI="http://127.0.0.1:34567", MILVUS="override", NEO4J="override")
    env = environment("storage", source, "/tmp/test-save")
    assert env["MILVUS_URI"] == source["MILVUS_URI"]
    assert env["RUN_KNOWLEDGE_STORAGE_TEST"] == "1"
    assert not {"MILVUS", "NEO4J", "MILVUS_DB_NAME", "TEST_PROVIDER_API_KEY", "AGENT_STACK_SMOKE_TOKEN"} & env.keys()


@pytest.mark.parametrize("script,suite", [
    ("test_backend.sh", "services"), ("test_backend.sh", "integration"), ("test_backend.sh", "storage"),
    ("test_backend.sh", "e2e-api"), ("test_isolated.sh", "services"), ("test_storage.sh", ""),
])
def test_dotenv_refused_before_uv_or_docker(tmp_path, script, suite):
    target = tmp_path / (SCRIPTS / script).relative_to(PROJECT_ROOT)
    target.parent.mkdir(parents=True)
    target.write_bytes((SCRIPTS / script).read_bytes())
    (tmp_path / ".env").write_text("DATABASE_URL=business\n")
    # 即使检查回归，临时目录也没有 Docker 配置或 uv 项目。
    env = {"PATH": os.defpath, "SANDBOX_TEST_POSTGRES_URL": TEST_DB, "SANDBOX_TEST_REDIS_URL": TEST_REDIS}
    result = subprocess.run(["bash", str(target), suite], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 2 and ".env" in result.stderr


def test_optional_dotenv_is_literal_and_process_values_win(tmp_path, monkeypatch):
    path = tmp_path / ".env.test"
    assert with_test_defaults("provider", {}, path) == {}
    monkeypatch.setenv("BUSINESS_KEY", "not-for-tests")
    path.write_text(
        "TEST_PROVIDER_BASE_URL=http://127.0.0.1:10000/v1\n"
        "TEST_PROVIDER_MODEL=file-model\n"
        "TEST_PROVIDER_API_KEY=${BUSINESS_KEY}\n"
        "AGENT_STACK_SMOKE_TOKEN=deployed-only\n"
        "DATABASE_URL=business\nPATH=not-a-path\n"
    )
    source = {"TEST_PROVIDER_MODEL": "chosen", "TEST_PROVIDER_BASE_URL": ""}
    assert with_test_defaults("provider", source, path) == {
        **source, "TEST_PROVIDER_API_KEY": "${BUSINESS_KEY}",
    }
    assert with_test_defaults("e2e", {}, path) == {"AGENT_STACK_SMOKE_TOKEN": "deployed-only"}
    assert with_test_defaults("offline", {}, path) == {}


def test_langfuse_project_is_explicit_and_only_in_e2e(tmp_path):
    path = tmp_path / ".env.test"
    project = {
        "TEST_LANGFUSE_BASE_URL": "https://traces.example.com",
        "TEST_LANGFUSE_PUBLIC_KEY": "test-public",
        "TEST_LANGFUSE_SECRET_KEY": "test-secret",
    }
    path.write_text("LANGFUSE_SECRET_KEY=business\n" + "".join(f"{key}={value}\n" for key, value in project.items()))
    assert with_test_defaults("e2e-api", {}, path, script="test_isolated.sh") == project
    assert with_test_defaults("e2e", {}, path) == project
    assert with_test_defaults("provider", {}, path) == {}
    assert with_test_defaults("direct", {}, path) == {}


def test_file_cannot_redirect_automatic_services_or_enable_storage_twice(tmp_path):
    path = tmp_path / ".env.test"
    path.write_text(
        f"SANDBOX_TEST_POSTGRES_URL={TEST_DB}\nSANDBOX_TEST_REDIS_URL={TEST_REDIS}\n"
        "RUN_KNOWLEDGE_STORAGE_TEST=1\nNEO4J_URI=bolt://local.test:17687\nPERF_USERS=2\n"
        "TEST_PROVIDER_API_KEY=provider-only\nRUN_KNOWLEDGE_OCR_TEST=1\n"
    )
    db = {"SANDBOX_TEST_POSTGRES_URL": TEST_DB, "SANDBOX_TEST_REDIS_URL": TEST_REDIS}
    assert with_test_defaults("storage", {}, path, script="test_storage.sh") == db
    assert with_test_defaults("performance", {}, path, script="test_isolated.sh") == {"PERF_USERS": "2"}
    assert with_test_defaults("services", {}, path, script="test_isolated.sh") == {}
    assert with_test_defaults("services", {}, path) == {
        **db, "RUN_KNOWLEDGE_STORAGE_TEST": "1", "NEO4J_URI": "bolt://local.test:17687",
    }
    assert with_test_defaults("services", {"RUN_KNOWLEDGE_STORAGE_TEST": "0"}, path) == {
        **db, "RUN_KNOWLEDGE_STORAGE_TEST": "0",
    }
    chained = {"AGENT_STACK_TEST_ENV_LOADED": "1"}
    assert with_test_defaults("services", chained, path) == chained
    for suite in ("unit", "offline", "direct"):
        assert with_test_defaults(suite, {}, path) == {"RUN_KNOWLEDGE_OCR_TEST": "1"}


@pytest.mark.parametrize("suite", ["unit", "offline"])
def test_backend_ignores_both_dotenv_loaders_in_tests(tmp_path, suite):
    (tmp_path / ".env").write_text("DATABASE_URL=business\nMILVUS_URI=business\nNEO4J_URI=business\nFASTMCP_PORT=54321\n")
    child = environment(suite, os.environ, str(tmp_path))
    child["PYTHONPATH"] = str(PROJECT_ROOT)
    subprocess.run(
        [sys.executable, "-c", (
            "from test.support.suite_environment import load_backend_settings\n"
            "load_backend_settings()\n"
            "from backend.configs.config import Config, MilvusConfig, Neo4jConfig, config\n"
            "from dotenv import load_dotenv\n"
            "import fastmcp\n"
            "assert fastmcp.settings.port != 54321\n"
            "assert not load_dotenv('.env', override=True)\n"
            "assert not config.database_url and not config.milvus.uri\n"
            "assert config.neo4j.uri != 'business'\n"
            "assert all(c.model_config['env_file'] is None for c in (Config, MilvusConfig, Neo4jConfig))\n"
        )],
        cwd=tmp_path, env=child, check=True, timeout=15,
    )


def test_pytest_disables_backend_defaults_without_changing_explicit_files(tmp_path):
    from backend.configs.config import Config, MilvusConfig, Neo4jConfig

    for cls in (Config, MilvusConfig, Neo4jConfig):
        assert cls.model_config["env_file"] is None
    path = tmp_path / ".env"
    path.write_text("DASHSCOPE_API_KEY=fixture-only\n")
    assert Config(_env_file=path).dashscope_api_key == "fixture-only"


def test_normal_backend_import_still_loads_the_working_directory(tmp_path):
    (tmp_path / ".env").write_text("TEST_DOTENV_MARKER=from-file\n")
    subprocess.run(
        [sys.executable, "-c", "import backend, os; assert os.environ['TEST_DOTENV_MARKER'] == 'from-file'"],
        cwd=tmp_path, env={"PYTHONPATH": str(PROJECT_ROOT), "TEST_DOTENV_MARKER": "before"},
        check=True, timeout=15,
    )


def test_live_provider_only_runs_by_explicit_dispatch():
    workflow = SCRIPTS.parent / "provider-probe.yml"
    config = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert set(config["on"]) == {"workflow_dispatch"}
    job = config["jobs"]["provider"]
    assert job["environment"] == "provider-test"
    probe, = [s for s in job["steps"] if "TEST_PROVIDER_API_KEY" in s.get("env", {})]
    assert probe["run"].endswith("test_isolated.sh provider")
    assert "TEST_PROVIDER_API_KEY" not in (SCRIPTS.parent / "ci.yml").read_text()
