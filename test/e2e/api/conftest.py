"""启动真实 API。派发用例保留待领取的工作，执行用例使用独立数据库和 Worker。"""

import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from uuid import uuid4

import httpx
import pytest

from test.e2e.api.sessions import configure_chat, create_session, login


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
    # 空库由 Worker 启动时建表、初始化 LangGraph 并注册 Agent。队列为空时退出，让用例控制领取时机。
    subprocess.run(
        [sys.executable, "-m", "arq", "backend.worker.app.WorkerSettings", "--burst"],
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
def _stack(infrastructure, directory):
    from redis import Redis

    pg, redis, storage = infrastructure
    with _database(pg) as db:
        env = dict(
            os.environ,
            DATABASE_URL=db.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False),
            LANGGRAPH_DATABASE_URL=db.render_as_string(hide_password=False),
            REDIS_URL=redis,
            ARQ_QUEUE_NAME=db.database,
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
            with _api(env) as url:
                yield url, env
        finally:
            # ARQ 待领取队列没有 TTL。仅移除本次随机队列及其中尚未领取的作业。
            with Redis.from_url(redis, decode_responses=True) as connection:
                jobs = connection.zrange(env["ARQ_QUEUE_NAME"], 0, -1)
                connection.delete(env["ARQ_QUEUE_NAME"], *(f"arq:job:{job}" for job in jobs))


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
def model_spec(api_url):
    # 通过管理接口启用 API 启动时写入的聊天模型。只派发到独立 ARQ 队列，不调用供应商。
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
