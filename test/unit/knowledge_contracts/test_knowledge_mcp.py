"""通过真正的 Streamable HTTP 传输、登录鉴权、内存库验证单库授权，存储和模型离线替代。"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import wraps
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.knowledge_mcp import KnowledgeMcp, KnowledgeMcpTransport
from backend.api.middleware import AuthMiddleware
from backend.api.router.knowledge.mcp import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Department, KnowledgeBase, KnowledgeFile, KnowledgeIdentity, KnowledgeMcpKey, User
from backend.services.identity_service.auth import create_access_token
from backend.services.knowledge_service import mcp as knowledge_mcp
from backend.services.knowledge_service.repositories import KnowledgeFileRepository

KEYS = "/api/knowledge/bases/books/mcp-keys"


class Database(Session):
    async def execute(self, statement):
        return super().execute(statement)

    async def scalar(self, statement):
        return super().scalar(statement)

    async def scalars(self, statement):
        return super().scalars(statement)

    async def get(self, *args, **kwargs):
        return super().get(*args, **kwargs)

    async def commit(self):
        super().commit()


def with_transport(test):
    """AnyIO 任务组必须在同一个协程中进入和退出。"""

    @wraps(test)
    async def wrapped(self):
        async with self.mcp.manager.run():
            await test(self)

    return wrapped


class KnowledgeMcpTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "jwt_secret", "temporary-test-key"))
        self.enterContext(patch.object(config, "knowledge_mcp_allowed_hosts", "localhost:*"))
        engine = create_engine("sqlite:///:memory:")
        self.addCleanup(engine.dispose)
        for model in (User, Department, KnowledgeIdentity, KnowledgeBase, KnowledgeFile, KnowledgeMcpKey):
            model.__table__.create(engine)
        self.db = self.enterContext(Database(engine, expire_on_commit=False))
        self.owner = User(uid="owner", email="owner@example.org", password_hash="v")
        self.reader = User(uid="reader", email="reader@example.org", password_hash="v")
        self.base = KnowledgeBase(kb_id="books", name="Books", uid="owner", settings={})
        self.db.add_all([
            self.owner, self.reader, self.base,
            KnowledgeBase(kb_id="other", name="Other", uid="owner", settings={}),
        ])
        for file_id, kb_id, status in [("one", "books", "indexed"), ("two", "books", "parsed"), ("x", "other", "indexed")]:
            self.db.add(KnowledgeFile(
                file_id=file_id, kb_id=kb_id, original_file_name=file_id + ".txt",
                content_type="text/plain", file_size=13, original_object_name="original/" + file_id,
                markdown_object_name="private/" + file_id, status=status,
            ))
        await self.db.commit()

        async def db():
            yield self.db

        self.enterContext(patch("backend.api.knowledge_mcp.session_context", asynccontextmanager(db)))
        app = FastAPI()
        app.state.knowledge_mcp = KnowledgeMcp()
        app.add_middleware(AuthMiddleware)
        app.add_middleware(KnowledgeMcpTransport)
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = db
        self.mcp = app.state.knowledge_mcp
        self.http = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost:5050")
        )
        self.auth = self.login(self.owner)

    def login(self, user):
        token = create_access_token(user.id, user.uid, user.email, password_hash=user.password_hash)
        return {"Authorization": f"Bearer {token}"}

    async def issue(self, auth=None):
        result = await self.http.post(KEYS, headers=auth or self.auth, json={"name": " OCR ", "ttl_days": 7})
        assert result.status_code == 201, result.text
        assert result.headers["cache-control"] == "no-store"
        data = result.json()
        assert data["name"] == "OCR"
        assert "digest" not in data and data["token"].startswith("kbmcp_")
        self.key = {"Authorization": "Bearer " + data["token"]}
        return data

    async def rpc(self, method="tools/list", params=None, headers=None):
        return await self.http.post(
            "/api/mcp",
            headers={"Accept": "application/json, text/event-stream", **(self.key if headers is None else headers)},
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        )

    async def call(self, name, **arguments):
        response = await self.rpc("tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    @with_transport
    async def test_separate_authentication_and_single_display(self):
        assert (await self.http.get(KEYS)).status_code == 401
        for headers in ({}, self.auth, {"Authorization": "Bearer personal_key"}):
            response = await self.rpc(headers=headers)
            assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
        for payload in ({"name": " "}, {"name": "X", "ttl_days": 366}, {"name": "X", "kb_id": "other"}):
            assert (await self.http.post(KEYS, headers=self.auth, json=payload)).status_code == 422
        data = await self.issue()
        assert (await self.http.get(KEYS, headers=self.key)).status_code == 401
        listed = (await self.http.get(KEYS, headers=self.auth)).json()
        assert len(listed) == 1 and set(listed[0]) == set(data) - {"token"}
        assert listed[0]["prefix"] == data["prefix"] and listed[0]["id"] == data["id"]
        row = await self.db.scalar(select(KnowledgeMcpKey))
        assert row.digest != data["token"] and row.uid == "owner"
        assert (await self.rpc(headers={**self.key, "Origin": "https://example.org"})).status_code == 403
        assert (await self.rpc(headers={**self.key, "Host": "example.org"})).status_code == 421
        other = KEYS.replace("books", "other")
        assert (await self.http.delete(f"{other}/{row.id}", headers=self.auth)).status_code == 404
        assert (await self.rpc()).status_code == 200
        assert (await self.http.delete(f"{KEYS}/{row.id}", headers=self.auth)).status_code == 200
        assert (await self.rpc()).status_code == 401

    @with_transport
    async def test_current_management_permission_status_and_expiration(self):
        self.base.settings = {"_share": {"version": 2, "read_scope": {"access_level": "global"},
                                         "manage_scope": {"access_level": "global"}}}
        await self.db.commit()
        reader = self.login(self.reader)
        assert (await self.http.get(KEYS, headers=reader)).status_code == 403
        assert (await self.http.post(KEYS, headers=reader, json={"name": "other"})).status_code == 403
        identity = KnowledgeIdentity(uid="reader", role="admin")
        self.db.add(identity)
        await self.db.commit()
        await self.issue(reader)
        assert (await self.rpc()).status_code == 200
        for item, name, value in [(identity, "role", "user"), (self.reader, "is_active", False), (self.base, "status", "disabled")]:
            original = getattr(item, name)
            setattr(item, name, value)
            await self.db.commit()
            assert (await self.rpc()).status_code == 401
            setattr(item, name, original)
            await self.db.commit()
        entry = await self.db.scalar(select(KnowledgeMcpKey))
        entry.expires_at = datetime.now(UTC) - timedelta(days=1)
        await self.db.commit()
        assert (await self.rpc()).status_code == 401
        assert (await self.http.get(KEYS, headers=self.auth)).json() == []

    @with_transport
    async def test_managed_documents_follow_issuer_after_owner_loses_department_role(self):
        owners = Department(id=1, name="Creators")
        managers = Department(id=2, name="Editors")
        self.db.add_all([owners, managers])
        owner = KnowledgeIdentity(uid="owner", department_id=1, is_department_admin=True)
        manager = KnowledgeIdentity(uid="reader", department_id=2, is_department_admin=True)
        self.db.add_all([owner, manager])
        access = {"access_level": "department", "department_ids": [2]}
        self.base.settings = {"_managed": True, "_share": {"version": 2, "read_scope": access, "manage_scope": access}}
        await self.db.commit()
        await self.issue()
        owner_key = self.key
        await self.issue(self.login(self.reader))

        owners.is_active = False
        await self.db.commit()
        assert (await self.rpc(headers=owner_key)).status_code == 401
        personal = KnowledgeFileRepository(self.db)
        assert await personal.published_document("owner", "books", "one") is None
        assert await personal.search_published_files("owner", "books", "", 0, 10) == []

        files = (await self.call("search_file", kb_id="books"))["structuredContent"]
        assert files["total"] == 1 and [row["file_id"] for row in files["files"]] == ["one"]
        args = {"kb_id": "books", "file_id": "one"}
        with patch.object(knowledge_mcp, "get_storage") as storage:
            download = AsyncMock(return_value=b"First\nSecond")
            storage.return_value.adownload_file = download
            for hidden in ("two", "x"):
                assert (await self.call("open_kb_document", kb_id="books", file_id=hidden))["isError"]
            download.assert_not_awaited()
            opened = await self.call("open_kb_document", **args)
            assert "Second" in opened["structuredContent"]["content"]
            found = await self.call("find_kb_document", patterns=["second"], **args)
            assert found["structuredContent"]["windows"][0]["matched_lines"] == [2]

            async def replace_document(*args, **kwargs):
                document = await self.db.get(KnowledgeFile, "one")
                document.markdown_revision += 1
                await self.db.commit()
                return b"obsolete"

            download.side_effect = replace_document
            changed = await self.call("open_kb_document", **args)
            assert changed["isError"] and "obsolete" not in str(changed)

            async def demote_manager(*args, **kwargs):
                manager.is_department_admin = False
                await self.db.commit()
                return b"restricted"

            download.side_effect = demote_manager
            denied = await self.call("open_kb_document", **args)
            assert denied["isError"] and "restricted" not in str(denied)
            assert (await self.rpc()).status_code == 401
            assert (await self.http.get(KEYS, headers=self.login(self.reader))).status_code == 403

    @with_transport
    async def test_protocol_and_published_file_window(self):
        await self.issue()
        response = await self.rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "offline", "version": "1"}
        })
        assert "tools" in response.json()["result"]["capabilities"]
        tools = (await self.rpc()).json()["result"]["tools"]
        assert {t["name"] for t in tools} == {
            "list_kbs", "query_kb", "search_file", "find_kb_document", "open_kb_document"
        }
        assert all(t["annotations"]["readOnlyHint"] for t in tools)
        listed = await self.call("list_kbs", include_capabilities=True)
        assert [b["kb_id"] for b in listed["structuredContent"]["knowledge_bases"]] == ["books"]
        files = await self.call("search_file", query=".TXT", kb_name="Books")
        assert files["structuredContent"]["total"] == 1
        assert files["structuredContent"]["files"][0]["filename"] == "one.txt"
        assert (await self.call("search_file", kb_id="other"))["isError"]
        assert (await self.call("search_file"))["isError"]
        with patch.object(knowledge_mcp, "get_storage") as storage:
            storage.return_value.adownload_file = AsyncMock(return_value=b"First\nSecond\nThird")
            for file_id in ("x", "two"):
                assert (await self.call("open_kb_document", kb_id="books", file_id=file_id))["isError"]
            storage.assert_not_called()
            opened = await self.call("open_kb_document", kb_id="books", file_id="one", line=2, offset=0, window_size=1)
            assert opened["structuredContent"]["next_offset"] == 2
            assert "Second" in opened["structuredContent"]["content"]
            found = await self.call("find_kb_document", kb_id="books", file_id="one", patterns=["second"])
            assert found["structuredContent"]["windows"][0]["matched_lines"] == [2]

    @with_transport
    async def test_query_is_scoped_and_rechecks_revocation(self):
        data = await self.issue()
        hit = {"file_id": "one", "chunk_id": "a", "content": "answer", "private": "internal"}
        with patch.object(knowledge_mcp.knowledge_service, "search_chunks", AsyncMock(return_value={"hits": [hit]})) as search:
            assert (await self.call("query_kb", kb_id="other", query_text="x"))["isError"]
            assert (await self.call("query_kb", kb_id="books", query_text="x", uid="other"))["isError"]
            search.assert_not_called()
            reply = await self.call("query_kb", kb_id="books", query_text="x", file_name="one")
            assert reply["structuredContent"]["results"][0]["content"] == "answer"
            assert "internal" not in str(reply) and search.await_args.kwargs["options"].file_name == "one"
            search.side_effect = RuntimeError("secret-internal-address")
            reply = await self.call("query_kb", kb_id="books", query_text="x")
            assert reply["isError"] and "secret-internal-address" not in str(reply)

            async def revoke_while_searching(*args, **kwargs):
                await self.http.delete(f"{KEYS}/{data['id']}", headers=self.auth)
                return {"hits": [hit]}

            search.side_effect = revoke_while_searching
            reply = await self.call("query_kb", kb_id="books", query_text="x")
            assert reply["isError"] and "answer" not in str(reply)
