"""本地文件和 MinIO 测试共用的会话与附件路由。"""

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api.dependencies.auth import get_current_user
from backend.api.router.controller_v1.agents.capabilities import router as capabilities
from backend.api.router.workspace.sandbox import router as sandbox
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import AgentSession, User
from test.support.sqlite import SQLiteChatTestCase


class ChatFileCase(SQLiteChatTestCase):
    async def asyncSetUp(self):
        self.session.add(AgentSession(id=1, uid="user-1", thread_id="thread", agent_id="leader", title="test"))
        self.session.commit()
        user = self.session.get(User, 1)
        self.session.expunge(user)
        app = FastAPI()
        app.include_router(capabilities)
        app.include_router(sandbox)
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: self.db
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url="http://test"))
        self.target = {"thread_id": "thread", "destination": "/workspace", "name": "copy.md"}
