"""用 SQLite、应用路由和真实 MCP SDK 访问内存 HTTP 传输，所有身份与密钥均为测试值。"""

import asyncio
import base64
import hashlib
import ipaddress
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router import api_router
from backend.api.router.agents import mention_sessions
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.subagents.subagent_graph import SubAgentGraph
from backend.services.extension_service.mcp import personal_oauth as oauth
from backend.services.extension_service.mcp import personal_runtime as runtime
from backend.services.extension_service.mcp import service
from backend.services.extension_service.mcp.models import PersonalMcp
from backend.services.extension_service.mcp.personal import ConnectionFailed, read_secrets, store_secrets
from backend.services.knowledge_service import url_fetcher
from test.support.migrations import migration
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/mcp/personal"
URL = "https://docs.example.test/mcp"
SECOND = "https://docs.example.test/other"
SETTINGS = {
    "slug": "docs", "name": "Documents", "url": URL, "auth_mode": "bearer",
    "variables": {"TENANT": "X-Tenant"},
}
CREATE = {**SETTINGS, "values": {"TENANT": "private-tenant"}, "credential": "private-token"}


class Database(AsyncSessionAdapter):
    async def delete(self, row):
        self.session.delete(row)


class PersonalMcpTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            create_test_tables(conn, User, PersonalMcp)
        self.users = [User(uid=name, email=name + "@example.test", password_hash="-") for name in ("alice", "bob")]
        with Session(self.engine, expire_on_commit=False) as db:
            db.add_all(self.users)
            db.commit()
        self.user = self.users[0]
        self.endpoints = {
            URL: {
                "client_id": "example-client", "app_origin": "https://app.example.test",
                "authorize_url": "https://auth.example.test/login", "token_url": "https://auth.example.test/token",
                "scope": "mcp.read",
            },
            SECOND: {},
        }
        self.enterContext(patch.multiple(
            config, mcp_personal_endpoints=self.endpoints, mcp_servers={},
            model_credential_key=SecretStr(Fernet.generate_key().decode()),
        ))
        self.requests = []
        self.status = 200
        self.result = "found a document"
        self.output_schema = None
        self.app = FastAPI()
        self.app.include_router(api_router, prefix="/api")

        async def database():
            with Session(self.engine, expire_on_commit=False) as session:
                yield Database(session)
                session.commit()

        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
        ))
        self.enterContext(patch.object(runtime, "session_context", asynccontextmanager(database)))
        self.enterContext(patch.object(runtime, "_CONNECT_TIMEOUT_SECONDS", 2))
        for module in (runtime, oauth):
            self.enterContext(patch.object(module, "SSRFGuardTransport", lambda **_: httpx.MockTransport(self.remote)))

    async def remote(self, request: httpx.Request):
        self.requests.append(request)
        if request.url.host == "auth.example.test":
            form = parse_qs(request.content.decode())
            refresh = form["grant_type"] == ["refresh_token"]
            return httpx.Response(200, json={
                "access_token": "rotated-token" if refresh else "initial-token", "token_type": "Bearer",
                "refresh_token": "private-refresh", "expires_in": 300 if refresh else 1,
            })
        if self.status != 200:
            return httpx.Response(self.status, text="private-failure", headers={"location": "https://other.example.test/"})
        rpc = json.loads(request.content)
        method = rpc["method"]
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            result = {
                "protocolVersion": rpc["params"]["protocolVersion"], "capabilities": {"tools": {}},
                "serverInfo": {"name": "test-server", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": [{
                "name": "search", "description": "Read documents", "outputSchema": self.output_schema,
                "inputSchema": {"type": "object", "properties": {"term": {"type": "string"}}},
            }]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": self.result}]}
        else:
            raise AssertionError(method)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": rpc["id"], "result": result})

    async def create(self, data=CREATE):
        response = await self.http.post(PATH, json=data)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertNotIn("private-", response.text)
        return response.json()

    async def post(self, row, operation, **extra):
        return await self.http.post(f"{PATH}/{row['slug']}/{operation}", json={"revision": row["revision"], **extra})

    async def checked(self, row):
        checked = (await self.post(row, "check")).json()
        self.assertEqual(checked["status"], "connected", checked)
        self.assertEqual(checked["tools"], ["pmcp-docs_search"])
        return checked

    async def enable(self, row):
        enabled = (await self.post(row, "control", action="enable")).json()
        self.assertTrue(enabled["enabled"])
        return enabled

    async def tools(self, uid="alice", selected=()):
        return await runtime.with_personal_tools(SimpleNamespace(uid=uid, mcps=selected), ())

    async def test_private_crud_redaction_and_stale_writes(self):
        user = self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual((await self.http.get(PATH)).status_code, 401)
        self.app.dependency_overrides[get_current_user] = user
        first = await self.create()
        self.assertEqual(first["status"], "untested")
        self.assertFalse(first["enabled"])
        self.assertTrue(first["credential_set"])
        self.assertEqual((await self.http.post(PATH, json=CREATE)).status_code, 409)
        response = await self.http.get(PATH)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["servers"], [first])
        self.assertNotIn("private-", response.text)
        with self.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM personal_mcp")).mappings().one()
            self.assertTrue(row["encrypted"].startswith("enc:v1:"))
            self.assertNotIn("private-", str(row))
        update = {**SETTINGS, "revision": first["revision"], "name": "Renamed"}
        path = PATH + "/docs"
        self.user = self.users[1]
        self.assertEqual((await self.http.get(PATH)).json()["servers"], [])
        self.assertEqual((await self.http.put(path, json=update)).status_code, 404)
        self.assertEqual((await self.post(first, "check")).status_code, 404)
        self.assertEqual((await self.http.delete(path, params={"revision": first["revision"]})).status_code, 404)
        self.user = self.users[0]
        self.assertEqual((await self.http.put(path, json={**update, "url": SECOND})).status_code, 422)
        updated = (await self.http.put(path, json=update)).json()
        self.assertEqual(updated["name"], "Renamed")
        self.assertEqual((await self.http.put(path, json=update)).status_code, 409)
        self.assertEqual((await self.post(first, "control", action="disable")).status_code, 409)
        self.assertEqual(self.requests, [])
        await self.checked(updated)
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer private-token")
        self.assertEqual(self.requests[0].headers["x-tenant"], "private-tenant")
        current = (await self.http.get(PATH)).json()["servers"][0]
        changed = (await self.http.put(path, json={
            **update, "url": SECOND, "variables": {}, "revision": current["revision"],
        })).json()
        self.assertFalse(changed["credential_set"])
        self.assertEqual(changed["tools"], [])
        self.assertEqual((await self.http.delete(path, params={"revision": changed["revision"]})).status_code, 204)
        self.assertEqual((await self.http.get(PATH)).json()["servers"], [])

    async def test_invalid_network_command_and_header_input_is_never_reflected(self):
        for change in (
            {"uid": "bob"}, {"transport": "stdio", "command": "example"}, {"url": "http://localhost/"},
            {"url": "https://other.example.test/"}, {"url": URL + "?token=private-token"}, {"transport": "sse"},
            {"variables": {"TENANT": "Host"}}, {"variables": {"TENANT": "X-Forwarded-For"}},
            {"credential": "private-token\nX-Tenant: bad"}, {"auth_mode": "api_key", "api_key_header": "x-tenant"},
            {"values": {"TENANT": "private-tenant", "EXTRA": "private-value"}},
        ):
            response = await self.http.post(PATH, json={**CREATE, **change})
            self.assertEqual(response.status_code, 422, change)
            self.assertNotIn("private-", response.text)
        self.assertEqual(self.requests, [])
        with patch.object(config, "model_credential_key", SecretStr("")):
            self.assertEqual((await self.http.post(PATH, json=CREATE)).status_code, 503)
        self.assertEqual((await self.http.get(PATH)).json()["servers"], [])

    async def test_real_discovery_and_call_recheck_owner_revision_and_activation(self):
        row = await self.create()
        self.assertEqual((await self.post(row, "control", action="enable")).status_code, 422)
        row = await self.checked(row)
        self.assertFalse(any(json.loads(r.content)["method"] == "tools/call" for r in self.requests))
        self.assertEqual(await self.tools(), ())
        row = await self.enable(row)
        self.assertEqual(await self.tools("bob"), ())
        self.assertEqual(await self.tools(selected=["other"]), ())
        (tool,) = await self.tools()
        self.assertEqual(tool.name, "pmcp-docs_search")
        self.assertNotIn("private-", repr(tool))
        self.assertNotIn(tool.name, service._TOOLS)
        self.assertIn(self.result, str(await tool.ainvoke({"term": "hello"})))
        call = next(r for r in self.requests if json.loads(r.content)["method"] == "tools/call")
        self.assertEqual(json.loads(call.content)["params"]["arguments"], {"term": "hello"})
        self.assertEqual(call.headers["authorization"], "Bearer private-token")
        self.assertEqual(call.headers["x-tenant"], "private-tenant")
        self.result = "private-token"
        self.assertNotIn("private-token", str(await tool.ainvoke({"term": "hello"})))
        disabled = (await self.post(row, "control", action="disable")).json()
        self.assertFalse(disabled["enabled"])
        self.requests.clear()
        self.assertIn("失败", await tool.ainvoke({}))
        self.assertEqual(self.requests, [])
        cleared = (await self.post(disabled, "control", action="disconnect")).json()
        self.assertFalse(cleared["credential_set"])
        self.assertEqual(cleared["variables"], {})
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text("SELECT encrypted FROM personal_mcp")), "")

    async def test_discovery_failure_and_retry_are_separate_from_authorization(self):
        row = await self.create({**CREATE, "auth_mode": "api_key", "api_key_header": "X-API-Key"})
        for status in (302, 403, 503):
            self.status = status
            failure = await self.post(row, "check")
            self.assertNotIn("private-", failure.text)
            row = failure.json()
            self.assertEqual(row["status"], "failed")
            self.assertTrue(row["credential_set"])
            self.assertEqual(row["tools"], [])
        self.assertTrue(all(str(r.url) == URL for r in self.requests))
        self.assertEqual(self.requests[0].headers["x-api-key"], "private-token")
        self.assertNotIn("authorization", self.requests[0].headers)
        self.status = 200
        row = await self.checked(row)
        self.status = 401
        denied = (await self.post(row, "check")).json()
        self.assertEqual(denied["status"], "reconnect_required")
        self.assertFalse(denied["credential_set"])

    async def test_oauth_pkce_current_user_state_replay_and_refresh(self):
        row = await self.create({"name": "OAuth", "slug": "docs", "url": URL, "auth_mode": "oauth"})
        start = (await self.post(row, "authorize")).json()
        params = parse_qs(urlsplit(start["authorization_url"]).query)
        self.assertEqual(params["redirect_uri"], ["https://app.example.test/agent?tab=mcp&personal=1"])
        self.assertEqual(params["resource"], [URL])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        row["revision"] = start["revision"]
        auth = {"state": params["state"][0], "code": "temporary-code"}
        self.user = self.users[1]
        self.assertEqual((await self.post(row, "complete", **auth)).status_code, 404)
        self.user = self.users[0]
        self.assertEqual((await self.post(row, "complete", state="x" * 43, code="bad")).status_code, 403)
        self.assertEqual(self.requests, [])
        complete = await self.post(row, "complete", **auth)
        self.assertEqual(complete.status_code, 200, complete.text)
        self.assertNotIn("initial-token", complete.text)
        self.assertTrue(complete.json()["credential_set"])
        self.assertEqual((await self.post(row, "complete", **auth)).status_code, 409)
        form = parse_qs(self.requests[0].content.decode())
        digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).decode().rstrip("="), params["code_challenge"][0])
        await self.checked(complete.json())
        self.assertEqual(parse_qs(self.requests[1].content.decode())["refresh_token"], ["private-refresh"])
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer rotated-token")

    async def test_user_scoped_agent_graphs_and_mentions_with_the_same_service_id(self):
        await self.enable(await self.checked(await self.create()))
        self.user = self.users[1]
        await self.enable(await self.checked(await self.create({
            **CREATE, "credential": "bob-token", "values": {"TENANT": "uk"},
        })))
        for agent, uid, token, tenant in (
            (LeaderAgent(), "alice", "private-token", "private-tenant"),
            (SubAgentGraph(), "bob", "bob-token", "uk"),
        ):
            module = type(agent).__module__
            context = agent.agent_context.from_run(
                uid=uid, thread_id="test", run_id="run", request_id="input", model_spec="fake:offline",
            )
            with (
                patch(f"{module}.get_mcp_tools", AsyncMock(return_value=())),
                patch(f"{module}.load_chat_model", AsyncMock(return_value=object())),
                patch.object(agent, "_build_agent", AsyncMock()) as graph,
            ):
                await agent.get_agent(context)
            tool = next(tool for tool in graph.await_args.kwargs["tools"] if tool.name == "pmcp-docs_search")
            self.requests.clear()
            self.assertIn(self.result, str(await tool.ainvoke({"term": "sample"})))
            self.assertTrue(self.requests)
            for request in self.requests:
                self.assertEqual(request.headers["authorization"], "Bearer " + token)
                self.assertEqual(request.headers["x-tenant"], tenant)
        with patch.object(mention_sessions.AgentRepository, "get_by_slug_for_run_type") as agent:
            agent.return_value = SimpleNamespace(agent_config={})
            path = "/api/mention/mcps?agent_id=test"
            self.assertIn("pmcp-docs", (await self.http.get(path)).json())
            agent.return_value = SimpleNamespace(agent_config={"mcps": ["other"]})
            self.assertNotIn("pmcp-docs", (await self.http.get(path)).json())
        with Session(self.engine) as db:
            db.get(User, self.user.id).is_active = False
            db.commit()
        self.requests.clear()
        self.assertIn("失败", str(await tool.ainvoke({})))
        self.assertEqual(await self.tools("bob"), ())
        self.assertEqual(self.requests, [])

    async def test_allowlist_and_dns_checks_are_enforced_at_the_connection(self):
        row = await self.create()
        backend = AsyncMock()
        addresses = [ipaddress.ip_address(ip) for ip in ("1.1.1.1", "::ffff:127.0.0.1")]
        with (
            patch.object(url_fetcher, "resolve_hostname_addresses", AsyncMock(return_value=addresses)) as resolve,
            patch.object(runtime, "SSRFGuardTransport", url_fetcher.SSRFGuardTransport),
            patch.object(url_fetcher, "_create_default_backend", return_value=backend),
        ):
            row = (await self.post(row, "check")).json()
            self.assertEqual(row["status"], "failed")
            resolve.assert_awaited_with("docs.example.test")
            backend.connect_tcp.assert_not_awaited()
        row = await self.enable(await self.checked(row))
        (tool,) = await self.tools()
        self.requests.clear()
        self.endpoints.pop(URL)
        self.assertIn("失败", str(await tool.ainvoke({})))
        self.assertEqual(await self.tools(), ())
        self.assertEqual(self.requests, [])

    async def test_changed_tool_with_external_schema_is_rejected_before_invocation(self):
        await self.enable(await self.checked(await self.create()))
        (tool,) = await self.tools()
        self.output_schema = {"type": "object", "properties": {"text": {"$ref": "https://other.example.test/schema"}}}
        self.requests.clear()
        self.assertIn("失败", str(await tool.ainvoke({})))
        self.assertEqual([json.loads(r.content)["method"] for r in self.requests], [
            "initialize", "notifications/initialized", "tools/list",
        ])
        self.assertEqual(await self.tools(), ())

    async def test_sse_session_uses_only_the_declared_post_target(self):
        self.endpoints[URL]["sse_post_url"] = "https://docs.example.test/messages"
        row = await self.create({**CREATE, "transport": "sse"})
        messages = asyncio.Queue()

        class Events(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"event: endpoint\ndata: /messages?session_id=test\n\n"
                while True:
                    yield await messages.get()

        async def stream(request):
            if request.method == "GET":
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Events())
            reply = await self.remote(request)
            if reply.status_code == 200:
                await messages.put(b"event: message\ndata: " + reply.content + b"\n\n")
            return httpx.Response(202)

        with patch.object(runtime, "SSRFGuardTransport", lambda **_: httpx.MockTransport(stream)):
            row = await self.checked(row)
        self.assertTrue(self.requests)
        for request in self.requests:
            self.assertEqual(request.url.path, "/messages")
            self.assertEqual(request.headers["authorization"], "Bearer private-token")
        with Session(self.engine) as db:
            route = runtime.Route.from_row(db.get(PersonalMcp, ("alice", "docs")))
        exchange = runtime.Exchange(route, checking=True)
        for url in ("https://docs.example.test/other", "https://unapproved.example.test/messages"):
            request = httpx.Request("POST", url)
            with self.assertRaises(ConnectionFailed):
                await exchange._authenticate(request)
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("x-tenant", request.headers)

    async def test_late_denial_does_not_revoke_a_rotated_secret(self):
        await self.enable(await self.checked(await self.create()))
        with Session(self.engine) as db:
            route = runtime.Route.from_row(db.get(PersonalMcp, ("alice", "docs")))
        exchange = runtime.Exchange(route)
        request = httpx.Request("POST", URL)
        await exchange._authenticate(request)
        with Session(self.engine) as db:
            row = db.get(PersonalMcp, ("alice", "docs"))
            store_secrets(row, {**read_secrets(row), "token": "rotated-token"})
            db.commit()
        with self.assertRaises(ConnectionFailed):
            await exchange._response(httpx.Response(401, request=request))
        await runtime._report_denial(exchange)
        (tool,) = await self.tools()
        await tool.ainvoke({})
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer rotated-token")
        self.status = 401
        self.assertIn("失败", str(await tool.ainvoke({})))
        self.assertEqual(await self.tools(), ())
        latest = (await self.http.get(PATH)).json()["servers"][0]
        self.assertFalse(latest["credential_set"])
        self.assertEqual(latest["status"], "reconnect_required")

    async def test_authorization_expires_and_disconnect_invalidates_pending_code(self):
        original = await self.create({"name": "OAuth", "slug": "docs", "url": URL, "auth_mode": "oauth"})
        with patch.object(oauth.time, "time", return_value=10):
            start = (await self.post(original, "authorize")).json()
        state = parse_qs(urlsplit(start["authorization_url"]).query)["state"][0]
        row = {**original, "revision": start["revision"]}
        self.assertEqual((await self.post(row, "complete", code="expired", state=state)).status_code, 403)
        start = (await self.post(row, "authorize")).json()
        state = parse_qs(urlsplit(start["authorization_url"]).query)["state"][0]
        row["revision"] = start["revision"]
        self.assertEqual((await self.post(row, "control", action="disconnect")).status_code, 200)
        self.assertEqual((await self.post(row, "complete", code="disconnected", state=state)).status_code, 409)
        self.assertEqual(self.requests, [])

    def test_migration_is_safe_for_new_and_orm_created_tables(self):
        module = migration("0065_personal_mcp.py")
        self.assertEqual(module.down_revision, "0061_parity_merge")
        with self.engine.begin() as conn, patch.object(module, "op", Operations(MigrationContext.configure(conn))):
            module.upgrade()
            module.downgrade()
            self.assertNotIn("personal_mcp", inspect(conn).get_table_names())
            module.upgrade()
            columns = {col["name"] for col in inspect(conn).get_columns("personal_mcp")}
            self.assertEqual(columns, set(PersonalMcp.__table__.columns.keys()))
