"""启动真实 API。派发用例保留待领取的工作，执行用例使用独立数据库和 Worker。"""

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest

from test import PROJECT_ROOT
from test.e2e.api.sessions import configure_chat, configure_replay, create_session, login
from test.support.chat_replay import replay_server
from test.support.empty_docker import empty_docker_engine
from test.support.langfuse import langfuse_settings


@contextmanager
def _database(url):
    import psycopg
    from psycopg import sql
    from sqlalchemy.engine import make_url

    admin = make_url(url).set(drivername="postgresql")
    name = "e2e_" + uuid4().hex
    target = admin.set(database=name)
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield target
        finally:
            connection.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@contextmanager
def _process(module, *args, env, pass_fds=()):
    process = subprocess.Popen([sys.executable, "-m", module, *args], pass_fds=pass_fds, env=env)
    try:
        yield process
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


@contextmanager
def _api(env):
    # 用部署入口初始化空库和共享预设，Worker 的启动时机由用例控制。
    subprocess.run(
        [sys.executable, "-m", "backend.bootstrap.app"],
        check=True, env=env, timeout=120,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        fd = listener.fileno()
        with _process(
            "uvicorn", "backend.api.main:app", "--fd", str(fd), "--no-access-log", pass_fds=(fd,), env=env,
        ) as process:
            with httpx.Client(base_url=url, timeout=1, trust_env=False) as probe:
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        pytest.fail(f"API 启动失败，退出码 {process.returncode}")
                    try:
                        if probe.get("/api/auth/me").status_code == 401:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.2)
                else:
                    pytest.fail("等待 API 就绪超时")
            yield url


@pytest.fixture(scope="session")
def infrastructure():
    pg = os.getenv("SANDBOX_TEST_POSTGRES_URL")
    redis = os.getenv("SANDBOX_TEST_REDIS_URL")
    if not pg or not redis:
        pytest.skip("需要独立的 PostgreSQL 和 Redis 测试服务")

    from test.support.object_storage import isolated_minio

    with isolated_minio() as storage:
        yield pg, redis, storage


@contextmanager
def _stack(infrastructure, directory, *, mcp_servers=None):
    from cryptography.fernet import Fernet
    from redis import Redis

    # Config 从源码根目录读取 .env。避免测试进程加载本机业务配置。
    if (PROJECT_ROOT / ".env").exists():
        pytest.fail("API E2E 需要不含 .env 的独立测试目录，请从干净检出运行")
    for server in (mcp_servers or {}).values():
        if urlsplit(server["url"]).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("测试 MCP 只连接回环地址")
    keep = {"PATH", "HOME", "LANG", "TMPDIR", "LD_LIBRARY_PATH", "VIRTUAL_ENV", "UV_CACHE_DIR"}
    if os.getenv("RUN_KNOWLEDGE_STORAGE_TEST") == "1":
        keep.update({"MILVUS_URI", "MILVUS_TOKEN", "NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD"})
    pg, redis, storage = infrastructure
    with _database(pg) as db, empty_docker_engine() as docker_socket:
        env = dict(
            {name: os.environ[name] for name in keep if name in os.environ},
            PYTHON_DOTENV_DISABLED="1",
            FASTMCP_ENV_FILE=os.devnull,
            HF_HUB_OFFLINE="1",
            MODEL_CREDENTIAL_KEY=Fernet.generate_key().decode(),
            MCP_SERVERS=json.dumps(mcp_servers or {}),
            MCP_CONNECT_TIMEOUT_SECONDS="2",
            MCP_TOOL_CALL_TIMEOUT_SECONDS="2",
            DATABASE_URL=db.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False),
            LANGGRAPH_DATABASE_URL=db.render_as_string(hide_password=False),
            REDIS_URL=redis,
            ARQ_QUEUE_NAME=db.database,
            SANDBOX_PROVIDER="docker",
            SANDBOX_DOCKER_SOCKET=docker_socket,
            SANDBOX_QUEUE_NAME=f"{db.database}:sandbox",
            SANDBOX_SERVICE_SECRET=secrets.token_urlsafe(32),
            ENABLE_RUN_QUEUE="true",
            JWT_SECRET=secrets.token_urlsafe(32),
            ADMIN_EMAILS="operator@example.com",
            DEFAULT_CHAT_MODEL="",
            MINIO_ENDPOINT=storage.minio_endpoint,
            MINIO_ACCESS_KEY=storage.minio_access_key,
            MINIO_SECRET_KEY=storage.minio_secret_key,
            MINIO_SECURE="false",
            MINIO_BUCKET="e2e-" + uuid4().hex,
            SAVE_DIR=str(directory),
        )
        try:
            with _api(env) as url, _process("backend.sandbox.main", env=env) as sandbox:
                # 运行结束后必须由独立的沙箱服务确认回收，Agent Worker 才能接续。
                with Redis.from_url(redis) as connection:
                    deadline = time.monotonic() + 90
                    while not connection.exists(env["SANDBOX_QUEUE_NAME"] + ":health-check"):
                        if sandbox.poll() is not None or time.monotonic() >= deadline:
                            pytest.fail("等待沙箱服务启动失败")
                        time.sleep(0.1)
                yield url, env
                assert sandbox.poll() is None, "沙箱服务提前退出"
        finally:
            # ARQ 待领取队列没有 TTL。仅移除本次随机队列及其中尚未领取的作业。
            with Redis.from_url(redis, decode_responses=True) as connection:
                for queue in (env["ARQ_QUEUE_NAME"], env["SANDBOX_QUEUE_NAME"]):
                    jobs = connection.zrange(queue, 0, -1)
                    connection.delete(queue, *(f"arq:job:{job}" for job in jobs))


@pytest.fixture(scope="session")
def api_url(infrastructure, tmp_path_factory):
    with _stack(infrastructure, tmp_path_factory.mktemp("workspace")) as (url, _):
        yield url


@pytest.fixture
def worker_stack(infrastructure, tmp_path):
    # Worker 的启动巡检扫描整库，必须与等待区用例使用不同的库和队列。
    with _stack(infrastructure, tmp_path) as (url, env):
        with httpx.Client(base_url=url, timeout=120, trust_env=False) as admin:
            login(admin, env["ADMIN_EMAILS"])
            yield admin, _process("backend.worker.worker_main", env=env)


@pytest.fixture(scope="session")
def replay_model():
    with replay_server() as model:
        yield model


@pytest.fixture(scope="session")
def replay_stack(infrastructure, tmp_path_factory, replay_model):
    tracing = langfuse_settings()
    with _stack(infrastructure, tmp_path_factory.mktemp("replay")) as (url, env):
        with httpx.Client(base_url=url, timeout=120, trust_env=False) as admin:
            login(admin, env["ADMIN_EMAILS"])
            model = configure_replay(admin, replay_model.url)
            with _process("backend.worker.worker_main", env={**env, **tracing}):
                yield admin, model


@pytest.fixture(scope="session")
def model_spec(api_url):
    # 通过管理接口启用 app-init 写入的聊天模型。只派发到独立 ARQ 队列，不调用供应商。
    with httpx.Client(base_url=api_url, trust_env=False) as admin:
        login(admin, "operator@example.com")
        return configure_chat(admin, enabled=True)


@pytest.fixture(scope="session")
def client(api_url):
    # 未被 Worker 领取的 Run 没有 Redis 事件。等服务端完成默认 15 秒阻塞读取后从数据库补发终态。
    with httpx.Client(base_url=api_url, timeout=35, trust_env=False) as owner:
        login(owner)
        yield owner


@pytest.fixture(scope="session")
def other(api_url):
    with httpx.Client(base_url=api_url, timeout=15, trust_env=False) as visitor:
        login(visitor)
        yield visitor


@pytest.fixture
def session(client, model_spec):
    return create_session(client, metadata={"model_spec": model_spec})
