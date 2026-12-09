"""模型服务的配置保留、缓存、三协议发现和连通性探测测试。"""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.api.entities.model import ModelProvider as ModelProviderSchema
from backend.configs import config as sys_config
from backend.database.models import ModelProvider
from backend.model import service
from backend.model.presets import MODEL_PROVIDER_PRESETS
from test.test_model_repository import SQLiteModelTestCase

_AsyncClient = httpx.AsyncClient


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.events = []
        self.error = False

    async def get(self, key):
        if self.error:
            raise RedisConnectionError("private connection error")
        return self.data.get(key)

    async def set(self, key, value, *, ex):
        if self.error:
            raise RedisConnectionError("private connection error")
        self.events.append(("set", key, ex))
        self.data[key] = value

    async def delete(self, key):
        if self.error:
            raise RedisConnectionError("private connection error")
        self.events.append(("delete", key))
        self.data.pop(key, None)


class ModelSchemaTest(unittest.TestCase):
    def test_schema_excludes_api_key_and_preserves_configured_values(self):
        provider = ModelProviderSchema(
            provider_id="local",
            name="Local",
            base_url="http://192.168.1.2:8000/v1/",
            embedding_base_url="http://192.168.1.2:8001/vectorize/?version=1",
            rerank_base_url="http://192.168.1.2:8002/v1/reranks/",
            api_key="secret-key",
            is_enabled=True,
            has_api_key=True,
            models=[{"model_id": "m1", "category": "embedding", "capabilities": []}],
        )
        dumped = provider.model_dump()
        self.assertNotIn("api_key", dumped)
        self.assertEqual(
            (dumped["base_url"], dumped["embedding_base_url"], dumped["rerank_base_url"]),
            (
                "http://192.168.1.2:8000/v1/",
                "http://192.168.1.2:8001/vectorize/?version=1",
                "http://192.168.1.2:8002/v1/reranks/",
            ),
        )


class ModelServiceTest(SQLiteModelTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.redis = FakeRedis()
        self.cache_patch = patch.object(service, "get_async_redis_client", return_value=self.redis)
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

    async def test_provider_reads_orm_record_and_resolves_public_model_identity(self):
        await self.insert_provider("custom", api_key="sk-plain-123")
        await self.db.commit()
        fetched = await service.get_model_provider(self.db, "custom")
        self.assertIsInstance(fetched, ModelProvider)
        self.assertEqual(fetched.api_key, "sk-plain-123")
        provider, _ = await self.repository.get_model_config_by_spec("custom:qwen3:8b")
        self.assertIs(fetched, provider)
        resolved = await service.get_enabled_model(self.db, "custom:qwen3:8b", category="chat")
        self.assertEqual(resolved.model_ref, "custom:qwen3:8b")
        self.assertEqual(resolved.provider_id, "custom")
        self.assertEqual(resolved.model_id, "qwen3:8b")
        with self.assertRaises(ValueError):
            await service.get_enabled_model(self.db, "", category="chat")

    async def test_provider_crud_lifecycle(self):
        created = await service.create_model_provider(
            self.db,
            provider_id="custom",
            name="Custom Anthropic",
            protocol="anthropic",
            base_url="https://api.anthropic.com/",
            api_key="sk-ant",
            is_enabled=True,
            models=[{"model_id": "claude-sonnet-5-5", "category": "chat", "capabilities": []}],
        )
        self.assertEqual(created, {"provider_id": "custom", "cache_refreshed": True})

        fetched = await service.get_model_provider(self.db, "custom")
        self.assertIsInstance(fetched, ModelProvider)
        self.assertEqual(fetched.protocol, "anthropic")
        self.assertEqual(fetched.base_url, "https://api.anthropic.com/")
        self.assertEqual(fetched.api_key, "sk-ant")

        with self.assertRaises(service.ModelProviderConflictError):
            await service.create_model_provider(
                self.db,
                provider_id="custom",
                name="Duplicate",
                base_url="https://api.anthropic.com",
            )

        await service.update_model_provider(
            self.db,
            "custom",
            base_url="https://api.anthropic.com/",
            is_enabled=True,
            models=[{"model_id": "claude-opus-5-5", "category": "chat", "capabilities": []}],
        )
        row = await self.repository.get_model_provider_by_id("custom")
        self.assertEqual(row.name, "Custom Anthropic")
        self.assertEqual(row.protocol, "anthropic")
        self.assertEqual(row.api_key, "sk-ant")

        deleted = await service.delete_model_provider(self.db, "custom")
        self.assertEqual(deleted, {"provider_id": "custom", "cache_refreshed": True})
        with self.assertRaises(LookupError):
            await service.get_model_provider(self.db, "custom")
        with self.assertRaises(LookupError):
            await service.delete_model_provider(self.db, "custom")

    async def test_custom_provider_cannot_claim_a_builtin_identifier(self):
        for preset in MODEL_PROVIDER_PRESETS:
            with self.subTest(provider_id=preset.provider_id), self.assertRaises(service.ModelProviderConflictError):
                await service.create_model_provider(
                    self.db, provider_id=preset.provider_id, name="Custom", base_url="https://custom.example/v1",
                )
        self.assertEqual(await self.repository.list_model_providers(), [])

    async def test_save_normalizes_historical_environment_names(self):
        for provider_id, expected_env in (("dashscope", "DASHSCOPE_API_KEY"), ("custom", "")):
            with self.subTest(provider_id=provider_id):
                stored = await self.insert_provider(provider_id, api_key_env="OPENAI_API_KEY")
                await self.db.commit()
                await service.update_model_provider(self.db, provider_id, base_url=stored.base_url)
                self.assertEqual(stored.api_key_env, expected_env)
                self.assertEqual(stored.api_key, "secret-key")

    async def test_commit_failure_rolls_back_and_does_not_refresh_cache(self):
        await self.insert_provider("local")
        await self.db.commit()
        self.db.commit.side_effect = SQLAlchemyError("secret-key")
        with self.assertRaisesRegex(RuntimeError, "更新模型供应商失败") as error:
            await service.update_model_provider(
                self.db,
                "local",
                base_url="http://localhost:11434/v1",
                is_enabled=False,
                models=[],
            )
        self.assertNotIn("secret-key", str(error.exception))
        self.assertEqual(self.redis.events, [])
        self.db.rollback.assert_awaited_once()

    async def test_save_settings_is_independent_of_redis_and_refreshes_catalog(self):
        await self.insert_provider("local")
        await self.db.commit()
        self.redis.error = True
        result = await service.update_model_provider(
            self.db,
            "local",
            base_url="http://localhost:11434/v1",
            is_enabled=True,
            models=[{"model_id": "qwen3:8b", "category": "chat", "capabilities": []}],
        )
        self.assertFalse(result["cache_refreshed"])
        with Session(self.engine) as verifier:
            self.assertIsNotNone(verifier.scalar(select(ModelProvider)))
        catalog = await service.build_model_catalog(self.db, category="chat")
        self.assertEqual(catalog["local"]["models"][0]["model_id"], "qwen3:8b")
        self.assertEqual(self.redis.events, [])

        self.redis.error = False
        result = await service.update_model_provider(
            self.db,
            "local",
            base_url="http://localhost:11434/v1",
            is_enabled=False,
            models=[{"model_id": "qwen3:8b", "category": "chat", "capabilities": []}],
        )
        self.assertTrue(result["cache_refreshed"])
        cached = json.loads(self.redis.data[service.MODEL_CATALOG_CACHE_KEY])
        self.assertEqual(cached, {})
        self.assertIn(("delete", service.MODEL_CATALOG_CACHE_KEY), self.redis.events)

    async def test_cache_rebuild_database_error_is_soft_after_write_and_strict_at_startup(self):
        with patch.object(
            service,
            "build_model_catalog",
            new=AsyncMock(side_effect=SQLAlchemyError("database unavailable")),
        ):
            self.assertFalse(await service.refresh_model_list_cache(self.db))
            with self.assertRaises(SQLAlchemyError):
                await service.refresh_model_list_cache(
                    self.db,
                    raise_on_database_error=True,
                )

    def http_mock(self, handler):
        return patch.object(
            service.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: _AsyncClient(
                transport=httpx.MockTransport(handler),
                **kwargs,
            ),
        )

    async def test_discovery_and_connection_resolve_saved_and_temporary_api_keys(self):
        preset = next(item for item in MODEL_PROVIDER_PRESETS if item.provider_id == "dashscope")
        await self.insert_provider("dashscope", base_url=preset.base_url)
        await self.insert_provider("custom", base_url=preset.base_url)
        await self.db.commit()
        cases = (
            ("builtin-config", "dashscope", "", preset.api_key_env, {}, "sk-config", "sk-config"),
            ("builtin-ignores-saved-env", "dashscope", "", "OPENAI_API_KEY", {}, "sk-config", "sk-config"),
            ("builtin-clear-literal", "dashscope", "sk-saved", "",
             {"api_key": "", "api_key_provided": True}, "sk-config", "sk-config"),
            ("saved-literal", "dashscope", "sk-literal", preset.api_key_env, {}, "sk-config", "sk-literal"),
            ("env-shaped-literal", "dashscope", "DASHSCOPE_API_KEY", "", {}, "sk-config", "DASHSCOPE_API_KEY"),
            ("temporary-literal", "dashscope", "", preset.api_key_env,
             {"api_key": "sk-draft", "api_key_provided": True}, "sk-config", "sk-draft"),
            ("missing-config", "dashscope", "", preset.api_key_env, {}, "", ""),
            ("custom-literal", "custom", "sk-custom", "DASHSCOPE_API_KEY", {}, "sk-config", "sk-custom"),
            ("custom-ignores-saved-env", "custom", "", "DASHSCOPE_API_KEY", {}, "sk-config", ""),
            ("custom-clear-literal", "custom", "sk-custom", "DASHSCOPE_API_KEY",
             {"api_key": "", "api_key_provided": True}, "sk-config", ""),
        )
        for source, provider_id, stored_key, stored_env, override, config_key, expected_key in cases:
            with self.subTest(source=source):
                await self.repository.update_model_provider(provider_id, api_key=stored_key, api_key_env=stored_env)
                await self.db.commit()
                captured = []

                def handler(request):
                    captured.append(request)
                    return httpx.Response(200, json={"data": [{"id": "qwen4-max"}]})

                with (
                    patch.object(sys_config, "dashscope_api_key", config_key),
                    self.http_mock(handler),
                ):
                    discovered = await service.discover_provider_models(
                        self.db, provider_id, base_url=preset.base_url, **override,
                    )
                    connected = await service.test_provider_connection(
                        self.db, provider_id, base_url=preset.base_url, **override,
                    )

                self.assertEqual([item["model_id"] for item in discovered], ["qwen4-max"])
                self.assertTrue(connected["success"])
                self.assertEqual(
                    [request.headers.get("authorization") for request in captured],
                    [f"Bearer {expected_key}" if expected_key else None] * 2,
                )
                saved = await self.repository.get_model_provider_by_id(provider_id)
                self.assertEqual(saved.api_key, stored_key)
                self.assertEqual(saved.api_key_env, stored_env)
                self.assertFalse(self.session.dirty)
                with Session(self.engine) as verifier:
                    self.assertEqual(verifier.get(ModelProvider, provider_id).api_key, stored_key)
                    self.assertEqual(verifier.get(ModelProvider, provider_id).api_key_env, stored_env)

    async def test_discovery_supports_openai_anthropic_and_gemini(self):
        await self.insert_provider("local")
        await self.insert_provider(
            "anthropic",
            name="Anthropic",
            base_url="https://api.anthropic.com",
            protocol="anthropic",
            api_key="sk-ant",
            enabled_models=[{"model_id": "claude-sonnet-4-6", "category": "chat", "capabilities": []}],
        )
        await self.insert_provider(
            "gemini",
            name="Gemini",
            base_url="https://generativelanguage.googleapis.com",
            protocol="gemini",
            api_key="AIza-key",
            enabled_models=[{"model_id": "gemini-2.5-pro", "category": "chat", "capabilities": []}],
        )
        await self.db.commit()

        def openai_handler(request):
            self.assertEqual(str(request.url), "http://localhost:11434/v1/models")
            self.assertEqual(request.headers["authorization"], "Bearer secret-key")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "text"},
                        {"id": "text"},
                        {"id": "vision", "capabilities": ["chat", "vision"]},
                        {"id": "vector", "type": "embedding"},
                        {"id": "rank", "capabilities": ["rerank"]},
                        {"id": "not-chat", "capabilities": {"chat": False}},
                    ]
                },
            )

        with self.http_mock(openai_handler):
            discovered = await service.discover_provider_models(
                self.db, "local", base_url="http://localhost:11434/v1"
            )
            self.assertEqual([item["model_id"] for item in discovered], ["text", "vision"])

        def anthropic_handler(request):
            self.assertEqual(request.url.path, "/v1/models")
            self.assertEqual(request.headers["x-api-key"], "sk-ant")
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-6"}]})

        with self.http_mock(anthropic_handler):
            discovered = await service.discover_provider_models(
                self.db, "anthropic", base_url="https://api.anthropic.com"
            )
            self.assertEqual([item["model_id"] for item in discovered], ["claude-sonnet-4-6"])

        def gemini_handler(request):
            self.assertEqual(request.url.path, "/v1beta/models")
            self.assertEqual(request.headers["x-goog-api-key"], "AIza-key")
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]},
                    ]
                },
            )

        with self.http_mock(gemini_handler):
            discovered = await service.discover_provider_models(
                self.db, "gemini", base_url="https://generativelanguage.googleapis.com"
            )
            self.assertEqual([item["model_id"] for item in discovered], ["gemini-2.5-pro"])

    async def test_http_failures_are_sanitized_and_redirects_not_followed(self):
        await self.insert_provider("local")
        await self.db.commit()
        for status in [301, 401, 429, 500]:
            requests = []

            def handler(request):
                requests.append(request)
                return httpx.Response(status, text="secret-key secret-header", headers={"Location": "https://elsewhere.example"})

            with self.subTest(status=status), self.http_mock(handler):
                with self.assertRaises(service.ModelConnectionError) as error:
                    await service.discover_provider_models(
                        self.db, "local", base_url="http://localhost:11434/v1"
                    )
                self.assertEqual(str(error.exception), "http_error")
                self.assertEqual(error.exception.status_code, status)
                self.assertEqual(len(requests), 1)

            with self.subTest(probe_status=status), self.http_mock(handler):
                result = await service.test_provider_connection(
                    self.db, "local", base_url="http://localhost:11434/v1"
                )
                self.assertFalse(result["success"])
                self.assertEqual(result["status_code"], status)
                self.assertNotIn("secret", json.dumps(result))

    async def test_timeout_transport_and_malformed_response(self):
        await self.insert_provider("local")
        await self.db.commit()
        for exception, code in [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "connection_error")]:
            def fail_handler(request, exc=exception):
                raise exc("secret-key", request=request)

            with self.subTest(code=code), self.http_mock(fail_handler):
                result = await service.test_provider_connection(
                    self.db, "local", base_url="http://localhost:11434/v1"
                )
                self.assertEqual(result["error"], code)

        for payload in [{}, {"data": [None]}, {"data": [{"id": ""}]}]:
            with self.subTest(payload=payload), self.http_mock(lambda request, p=payload: httpx.Response(200, json=p)):
                with self.assertRaises(service.ModelConnectionError):
                    await service.discover_provider_models(
                        self.db, "local", base_url="http://localhost:11434/v1"
                    )
