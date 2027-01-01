"""在集成测试里执行沙箱回收，Docker 接口模拟从未创建过容器。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import create_autospec, patch

from sqlalchemy.orm import Session

from backend.infrastructure.database.models import AgentRun
from backend.sandbox import service
from backend.sandbox.providers.docker.client import DockerClient
from backend.sandbox.providers.docker.provider import DockerProvider
from test.support.sqlite import AsyncSessionAdapter


async def release_sandbox(session: Session, run_id: str) -> None:
    """先提交执行段的状态，再由沙箱服务在新事务中确认释放。"""
    session.commit()

    @asynccontextmanager
    async def begin():
        with session.begin():
            yield AsyncSessionAdapter(session)

    await release_empty_sandboxes(SimpleNamespace(begin=begin), run_id)
    if session.get(AgentRun, run_id).runtime_cleanup_pending:
        raise AssertionError(f"沙箱服务未确认释放 {run_id}")


async def release_empty_sandboxes(sessions, *run_ids: str) -> None:
    """只替换 Docker 客户端。数据库锁、释放检查和提交都由沙箱服务执行。"""
    client = create_autospec(DockerClient, instance=True)
    client.inspect.return_value = None
    client.list_containers.return_value = []
    with patch.object(service, "get_session_maker", return_value=sessions):
        await service.release_candidates(DockerProvider(client=client), list(run_ids))
    if client.list_containers.await_count != len(run_ids):
        raise AssertionError(f"沙箱服务未逐一检查容器 {run_ids}")
