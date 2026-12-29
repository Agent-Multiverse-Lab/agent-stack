"""在独立事务中保存设置，通过注册工具调用模拟供应商。"""

import json
import unittest
from contextlib import asynccontextmanager
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from backend.api.dependencies.auth import get_current_user
from backend.api.router.extensions.web_search import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.credential_types import decrypt_credential
from backend.infrastructure.database.models import WebSearchSettings
from backend.services.extension_service.tools.builtin import web
from backend.services.extension_service.web import providers
from test.support.sqlite import AsyncSessionAdapter

PATH = "/api/agent/settings/web-search"
PAGE = "https://docs.python.org/3/tutorial/index.html"
SAMPLE = {"title": "Python", "url": PAGE, "content": "Overview", "score": 0}


class WebSearchSettingsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.migration = import_module("migrate.versions.0073_web_search_settings")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.upgrade()

        self.enterContext(patch.multiple(
            config, admin_emails="admin@example.test", model_credential_key=SecretStr(Fernet.generate_key().decode()),
            tavily_api_key="tavily-deployment-key", deepseek_api_key="", doubao_search_api_key="",
        ))
        self.user = SimpleNamespace(email="admin@example.test")

        async def database():
            with Session(self.engine) as session, session.begin():
                yield AsyncSessionAdapter(session)

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.app = app
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ))
        self.enterContext(patch.object(web, "get_session_maker", return_value=asynccontextmanager(database)))
        self.requests = []
        self.reply = httpx.Response(200, json={"results": [SAMPLE]})

        def respond(request):
            self.requests.append(request)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

        real_client = httpx.AsyncClient

        def offline(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return real_client(transport=httpx.MockTransport(respond), **kwargs)

        self.enterContext(patch.object(providers.httpx, "AsyncClient", offline))

    def stored(self):
        with self.engine.connect() as conn:
            return conn.execute(text("select * from web_search_settings")).mappings().one_or_none()

    def test_postgres_ddl_quotes_reserved_fetch_in_both_paths(self):
        output = StringIO()
        context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
        with Operations.context(context):
            self.migration.upgrade()
        fresh = CreateTable(WebSearchSettings.__table__).compile(dialect=postgresql.dialect())
        for ddl in (output.getvalue(), str(fresh)):
            self.assertIn('CHECK ("fetch" IN', ddl)

    async def test_admin_only_including_probes(self):
        self.user.email = "member@example.test"
        for status in (403, 401):
            for method, route, body in (
                ("GET", "", None), ("PUT", "/keys/tavily", {"api_key": "private-key"}),
                ("PUT", "/defaults/search", {"provider": "tavily"}),
                ("POST", "/test", {"provider": "tavily", "operation": "search"}),
            ):
                response = await self.client.request(method, PATH + route, json=body)
                self.assertEqual(response.status_code, status)
            self.app.dependency_overrides.pop(get_current_user, None)
        self.assertIsNone(self.stored())
        self.assertFalse(self.requests)

    async def test_encrypted_override_and_environment_after_clearing(self):
        initial = await self.client.get(PATH)
        self.assertEqual(initial.headers["cache-control"], "no-store")
        self.assertNotIn("tavily-deployment-key", initial.text)
        self.assertEqual(initial.json()["search"], {"selected": None, "effective": "tavily"})
        self.assertEqual(initial.json()["providers"][0]["source"], "environment")
        saved = await self.client.put(PATH + "/keys/tavily", json={"api_key": " local-override-secret "})
        self.assertEqual(saved.json()["providers"][0]["source"], "database")
        self.assertNotIn("local-override-secret", saved.text)
        self.assertNotIn("enc:v1:", saved.text)
        stored = self.stored()["tavily_ciphertext"]
        self.assertNotIn("local-override-secret", stored)
        self.assertEqual(decrypt_credential(stored), "local-override-secret")
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            with self.assertRaisesRegex(RuntimeError, "清除已保存的 API Key"):
                self.migration.downgrade()
            self.migration.upgrade()
        self.assertEqual(self.stored()["tavily_ciphertext"], stored)
        self.assertEqual((await self.client.get(PATH)).json(), saved.json())
        result = await web.web_search.ainvoke({"query": "Python"})
        self.assertEqual(result["results"][0]["relevant_content"], "Overview")
        self.assertEqual(result["results"][0]["score"], 0)
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer local-override-secret")
        self.assertEqual(str(self.requests[-1].url), "https://api.tavily.com/search")
        self.assertEqual(json.loads(self.requests[-1].content)["max_results"], 5)
        cleared = await self.client.put(PATH + "/keys/tavily", json={"api_key": " "})
        self.assertEqual(cleared.json(), initial.json())
        self.assertIsNone(self.stored()["tavily_ciphertext"])
        self.reply = httpx.Response(200, json={"results": [{"raw_content": "# Tutorial"}]})
        result = await web.web_fetch.ainvoke({"url": PAGE})
        self.assertEqual(result["content"], "# Tutorial")
        self.assertEqual(str(self.requests[-1].url), "https://api.tavily.com/extract")
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer tavily-deployment-key")
        self.assertEqual(json.loads(self.requests[-1].content)["urls"], [PAGE])
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            self.migration.downgrade()
            self.assertFalse(inspect(conn).has_table("web_search_settings"))

    async def test_switch_independent_defaults_between_tool_calls_and_never_replace_explicit_choice(self):
        for provider in ("deepseek", "doubao"):
            await self.client.put(PATH + "/keys/" + provider, json={"api_key": provider + "-secret"})
        await self.client.put(PATH + "/defaults/search", json={"provider": "doubao"})
        settings = (await self.client.put(PATH + "/defaults/fetch", json={"provider": "deepseek"})).json()
        self.assertEqual(settings["search"]["effective"], "doubao")
        self.assertEqual(settings["fetch"]["effective"], "deepseek")
        self.reply = httpx.Response(200, json={"Result": {"WebResults": [{
            "Title": "Python", "Url": PAGE, "Summary": "Summary", "Content": "Body", "RankScore": 0.3,
        }]}})
        result = await web.web_search.ainvoke({"query": "Python", "sites": ["python.org"], "block_hosts": ["other.org"]})
        self.assertEqual(result["provider"], "doubao")
        self.assertEqual(result["results"][0]["raw_content"], "")
        self.assertEqual(result["results"][0]["relevant_content"], "Summary")
        self.assertEqual(str(self.requests[-1].url), "https://open.feedcoopapi.com/search_api/web_search")
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer doubao-secret")
        self.assertEqual(json.loads(self.requests[-1].content)["Filter"], {
            "NeedUrl": True, "Sites": "python.org", "BlockHosts": "other.org",
        })
        self.reply = httpx.Response(200, json={"content": "# Python", "title": "Tutorial"})
        body = await web.web_fetch.ainvoke({"url": PAGE})
        self.assertEqual(body["format"], "markdown")
        self.assertEqual(body["url"], PAGE)
        self.assertEqual(str(self.requests[-1].url), "https://api.deepseek.com/v1/tools/fetch")
        self.assertEqual(json.loads(self.requests[-1].content), {"url": PAGE})
        await self.client.put(PATH + "/defaults/search", json={"provider": "deepseek"})
        self.reply = httpx.Response(200, json={"results": [{**SAMPLE, "summary": "Summary", "rerank_score": 2.6}]})
        result = await web.web_search.ainvoke({
            "query": "Python", "count": 2, "time_range": "2026-01-01..2026-02-01",
            "sites": ["python.org"], "block_hosts": ["other.org"], "include_raw_content": True,
        })
        self.assertEqual(str(self.requests[-1].url), "https://api.deepseek.com/v1/tools/search")
        self.assertEqual(json.loads(self.requests[-1].content), {
            "query": "Python site:python.org -site:other.org after:2026-01-01 before:2026-02-01",
            "count": 2, "need_content": True,
        })
        self.assertEqual(result["results"][0]["raw_content"], "Overview")
        self.assertEqual(result["results"][0]["score_max"], 3)
        await self.client.put(PATH + "/keys/deepseek", json={"api_key": ""})
        failed = await web.web_search.ainvoke({"type": "tool_call", "id": "call", "name": "web_search", "args": {"query": "q"}})
        self.assertEqual(failed.status, "error")
        self.assertEqual(len(self.requests), 3)
        reset = await self.client.put(PATH + "/defaults/search", json={"provider": None})
        self.assertEqual(reset.json()["search"]["effective"], "tavily")
        self.assertEqual(reset.json()["fetch"]["effective"], "deepseek")
        await self.client.put(PATH + "/keys/doubao", json={"api_key": ""})
        with self.engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            with self.assertRaisesRegex(RuntimeError, "自动选择"):
                self.migration.downgrade()

    async def test_draft_and_saved_probes_are_ephemeral_and_require_content(self):
        draft = {"provider": "deepseek", "operation": "search", "api_key": " draft-only-key "}
        tested = await self.client.post(PATH + "/test", json=draft)
        self.assertEqual(tested.json(), {"passed": True})
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer draft-only-key")
        self.assertEqual(json.loads(self.requests[0].content)["count"], 1)
        self.reply = httpx.Response(200, json={"content": "   "})
        result = await self.client.post(PATH + "/test", json={**draft, "operation": "fetch"})
        self.assertEqual(result.status_code, 502)
        self.assertEqual(json.loads(self.requests[-1].content), {"url": PAGE})
        self.reply = httpx.Response(200, json={"results": []})
        result = await self.client.post(PATH + "/test", json={"provider": "tavily", "operation": "search"})
        self.assertEqual(result.status_code, 502)
        self.assertIn("未返回搜索结果", result.text)
        self.assertEqual(self.requests[-1].headers["authorization"], "Bearer tavily-deployment-key")
        self.assertIsNone(self.stored())
        self.assertEqual((await web.web_search.ainvoke({"query": "q"}))["results"], [])

    async def test_invalid_credentials_never_reach_sql_or_leak_in_validation_errors(self):
        payload = {"api_key": "private-secret"}
        for method, path, body in (
            ("PUT", "/keys/tavily", {"api_key": "private-secret\nother"}),
            ("PUT", "/keys/tavily", {"api_key": [payload]}),
            ("PUT", "/keys/unknown", payload),
            ("PUT", "/defaults/search", {"provider": "deepseek"}),
            ("PUT", "/defaults/fetch", {"provider": "doubao"}),
            ("POST", "/test", {**payload, "provider": "doubao", "operation": "fetch"}),
            ("POST", "/test", {**payload, "provider": "tavily", "operation": "search", "url": "https://other.test/"}),
        ):
            response = await self.client.request(method, PATH + path, json=body)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("private-secret", response.text)
        with patch.object(config, "model_credential_key", SecretStr("")):
            failed = await self.client.put(PATH + "/keys/tavily", json=payload)
            self.assertEqual(failed.status_code, 422)
            self.assertNotIn("private-secret", failed.text)
        self.assertIsNone(self.stored())
        await self.client.put(PATH + "/keys/tavily", json=payload)
        with patch.object(config, "model_credential_key", SecretStr(Fernet.generate_key().decode())):
            failed = await self.client.post(PATH + "/test", json={"provider": "tavily", "operation": "search"})
            self.assertEqual(failed.status_code, 422)
        self.assertFalse(self.requests)

    async def test_rejects_untrusted_tool_parameters_and_unsafe_target_urls(self):
        for invalid in ("http://127.0.0.1", "https://a:b@example.org", "file:///tmp/file", "http://localhost",
                        "http://[::1]", "http://169.254.169.254", "https://10.0.0.1", "https://0x7f000001",
                        "https:example.org", "https://@example.org"):
            with self.assertRaises(ValidationError):
                await web.web_fetch.ainvoke({"url": invalid})
        for args in ({"api_key": "override"}, {"provider": "deepseek"}, {"query": " "},
                     {"sites": ["malformed domain"]}, {"count": 0}, {"time_range": "yesterday"}):
            with self.assertRaises(ValidationError):
                await web.web_search.ainvoke({"query": "Python", **args})
        self.assertFalse(self.requests)

    async def test_escaped_secret_in_successful_result_is_rejected(self):
        secret = 'private"token'
        with patch.object(config, "tavily_api_key", secret):
            self.reply = httpx.Response(200, json={"results": [{**SAMPLE, "content": secret}]})
            response = await self.client.post(PATH + "/test", json={"provider": "tavily", "operation": "search"})
            self.assertEqual(response.status_code, 502)
            self.assertNotIn("private", response.text)

    async def test_errors_and_echoed_secrets_do_not_reach_tool_or_api_results(self):
        for reply in (
            httpx.Response(302, headers={"Location": "https://other.test/"}),
            httpx.Response(432, json={"error": "private-body"}),
            httpx.Response(200, json={"results": [{**SAMPLE, "url": "javascript:private-body"}]}),
            httpx.Response(200, json={"results": [{**SAMPLE, "title": "tavily-deployment-key"}]}),
            httpx.Response(200, text="private-body"),
            httpx.ReadTimeout("private-body"),
        ):
            self.reply = reply
            result = await web.web_search.ainvoke({
                "type": "tool_call", "id": "call", "name": "web_search", "args": {"query": "q"},
            })
            self.assertEqual(result.status, "error")
            response = await self.client.post(PATH + "/test", json={"provider": "tavily", "operation": "search"})
            self.assertEqual(response.status_code, 502)
            for forbidden in ("private-body", "tavily-deployment-key", "other.test"):
                self.assertNotIn(forbidden, result.content)
                self.assertNotIn(forbidden, response.text)
        self.assertEqual({str(request.url) for request in self.requests}, {"https://api.tavily.com/search"})
