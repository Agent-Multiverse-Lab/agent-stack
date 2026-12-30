"""在随机 PostgreSQL schema 中执行真实的部署流程。"""

import asyncio
import os
from uuid import uuid4

import pytest
import sqlalchemy as sa
from psycopg.conninfo import make_conninfo
from sqlalchemy.ext.asyncio import create_async_engine

from backend.bootstrap.app import initialize_app
from backend.infrastructure.database import Base
from backend.infrastructure.database.schema import LANGGRAPH_TABLES
from backend.services.agent_service.library import discover_agents
from backend.services.model_service.presets import MODEL_PROVIDER_PRESETS


@pytest.mark.parametrize("separate", [False, True], ids=["shared", "separate"])
def test_app_init_serializes_deployments_and_checks_langgraph(separate):
    url = os.getenv("AGENT_STACK_SCHEMA_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("需要独立的 PostgreSQL 测试库")

    business = "app_init_" + uuid4().hex
    graph = business + "_graph" if separate else business
    schemas = {business, graph}
    admin = sa.create_engine(url)
    try:
        with admin.begin() as db:
            for schema in schemas:
                db.execute(sa.schema.CreateSchema(schema))
        try:
            asyncio.run(_check_deployment(admin.url, business, graph))
        finally:
            with admin.begin() as db:
                for schema in schemas:
                    db.execute(sa.schema.DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


async def _check_deployment(url: sa.URL, business: str, graph: str):
    engine = create_async_engine(
        url.set(drivername="postgresql+asyncpg"),
        connect_args={"server_settings": {"search_path": business}},
    )
    dsn = make_conninfo(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        options=f"-csearch_path={graph} -cstatement_timeout=10000",
    )
    try:
        # 旧版持锁事务会阻塞同库的 CREATE INDEX CONCURRENTLY。
        async with asyncio.timeout(30):
            await asyncio.gather(initialize_app(engine, dsn), initialize_app(engine, dsn))
        async with engine.begin() as db:
            tables = await db.run_sync(lambda conn: set(sa.inspect(conn).get_table_names()))
            expected = set(Base.metadata.tables) | {"alembic_version"}
            assert tables == (expected | LANGGRAPH_TABLES if graph == business else expected)
            assert set(await db.scalars(sa.text("SELECT slug FROM agent"))) == set(discover_agents()) == {"LeaderAgent", "search_agent"}
            providers = await db.scalars(sa.text("SELECT provider_id FROM model_provider"))
            assert set(providers) == {preset.provider_id for preset in MODEL_PROVIDER_PRESETS}
            await db.exec_driver_sql(f'ALTER TABLE "{graph}".checkpoint_writes RENAME TO missing_writes')
        with pytest.raises(RuntimeError, match="LangGraph 缺少表 checkpoint_writes"):
            await initialize_app(engine, dsn)
    finally:
        await engine.dispose()
