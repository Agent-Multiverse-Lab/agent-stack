"""Settings 管理入口：内置供应商模板、保存和凭据脱敏。"""

import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from backend.api.dependencies.auth import get_current_user
from backend.api.router.models.providers import router
from backend.api.router.models.schemas import ModelProvider, ModelProviderResponse
from backend.configs import config
from backend.infrastructure.database import User, get_db
from backend.services.identity_service.auth import is_admin_user
from backend.services.model_service import service
from test.support.sqlite import SQLiteModelTestCase


class ModelSchemaTest(unittest.TestCase):
    def test_schema_excludes_api_key_and_preserves_configured_values(self):
        provider = ModelProvider(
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


class ModelSettingsTest(SQLiteModelTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        refresh = patch.object(
            service,
            "refresh_model_list_cache",
            new_callable=AsyncMock,
            return_value=True,
        )
        refresh.start()
        self.addCleanup(refresh.stop)

    async def test_save_preserves_hidden_parameters_and_key_and_updates_category_urls(self):
        await self.insert_provider(
            "dashscope",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
            rerank_base_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
            extra_headers={"X-Private": "header-secret"},
            enabled_models=[
                {
                    "model_id": "qwen3-rerank",
                    "category": "rerank",
                }
            ],
        )
        await self.db.commit()
        with patch.object(service, "_request_json", new_callable=AsyncMock) as remote:
            await service.update_model_provider(
                self.db,
                "dashscope",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
                rerank_base_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
                models=[{"model_id": "qwen3-rerank", "category": "rerank", "capabilities": ["chat"]}],
            )
            remote.assert_not_called()
        saved = await self.repository.get_model_provider_by_id("dashscope")
        self.assertEqual(saved.api_key, "secret-key")
        self.assertEqual(saved.extra_headers, {"X-Private": "header-secret"})
        self.assertEqual(saved.enabled_models[0]["category"], "rerank")
        self.assertEqual(saved.enabled_models[0]["capabilities"], ["chat"])
        self.assertEqual(saved.embedding_base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings")
        self.assertEqual(saved.rerank_base_url, "https://dashscope.aliyuncs.com/compatible-api/v1/reranks")
        self.assertFalse(saved.is_enabled)
        await service.update_model_provider(
            self.db,
            "dashscope",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            embedding_base_url="https://embed.example/v1/embeddings",
            rerank_base_url="https://rerank.example/v1/reranks",
            models=[{"model_id": "qwen3-rerank", "category": "rerank", "capabilities": ["chat"]}],
            api_key="",
            api_key_provided=True,
        )
        self.assertEqual(saved.api_key, "")
        self.assertEqual(saved.embedding_base_url, "https://embed.example/v1/embeddings")
        self.assertEqual(saved.rerank_base_url, "https://rerank.example/v1/reranks")

    async def test_details_read_database_and_missing_records_are_not_synthesized(self):
        await service.ensure_builtin_model_providers(self.db)
        with patch.object(config, "deepseek_api_key", ""):
            template = await service.get_model_provider(self.db, "deepseek")
        self.assertEqual(template.name, "DeepSeek")
        self.assertEqual(template.base_url, "https://api.deepseek.com/v1")
        self.assertFalse(template.is_enabled)
        self.assertEqual(len(template.enabled_models), 2)
        self.assertIs(template, await self.repository.get_model_provider_by_id("deepseek"))
        with self.assertRaises(LookupError):
            await service.get_model_provider(self.db, "ollama")
        with self.assertRaises(LookupError):
            await service.update_model_provider(
                self.db,
                "ollama",
                base_url="http://localhost:11434/v1",
            )

    async def test_response_resolves_builtin_config_and_ignores_saved_environment_names(self):
        for provider_id, stored_key, config_key, expected in (
            ("dashscope", "", "", False),
            ("dashscope", "", "fake-config-secret", True),
            ("dashscope", "fake-literal-secret", "", True),
            ("custom", "", "fake-config-secret", False),
            ("custom", "fake-literal-secret", "fake-config-secret", True),
        ):
            with self.subTest(provider_id=provider_id, has_literal=bool(stored_key), has_config=bool(config_key)):
                stored = await self.repository.get_model_provider_by_id(provider_id)
                if stored is None:
                    stored = await self.insert_provider(provider_id)
                stored.api_key = stored_key
                stored.api_key_env = "DASHSCOPE_API_KEY"
                with patch.object(config, "dashscope_api_key", config_key):
                    response = ModelProviderResponse.model_validate(stored)
                self.assertIs(response.has_api_key, expected)
                self.assertNotIn("api_key", response.model_dump())
                self.assertEqual(stored.api_key, stored_key)
                self.assertEqual(response.api_key_env, "DASHSCOPE_API_KEY" if provider_id == "dashscope" else "")

    async def test_provider_http_returns_env_name_and_resolved_key_presence(self):
        await self.insert_provider("dashscope", api_key="", api_key_env="DASHSCOPE_API_KEY")
        await self.db.commit()
        user = self.session.get(User, self.user_id)
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_user():
            return user

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_current_user] = get_test_user
        app.dependency_overrides[get_db] = get_test_db
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            for config_key, expected in (("", False), ("fake-config-secret", True)):
                with self.subTest(has_config=bool(config_key)), patch.object(config, "dashscope_api_key", config_key):
                    listed = await client.get("/api/models/providers")
                    detail = await client.get("/api/models/providers/dashscope")
                    self.assertEqual(listed.status_code, 200)
                    self.assertEqual(detail.status_code, 200)
                    provider = detail.json()["data"]
                    self.assertEqual(listed.json()["data"], [provider])
                    self.assertIs(provider["has_api_key"], expected)
                    self.assertNotIn("api_key", provider)
                    self.assertEqual(provider["api_key_env"], "DASHSCOPE_API_KEY")
                    for secret in ("fake-env-secret", "fake-config-secret"):
                        self.assertNotIn(secret, listed.text)
                        self.assertNotIn(secret, detail.text)

    async def test_empty_key_reference_allows_url_changes_without_resubmitting_key(self):
        stored = await self.insert_provider(
            "dashscope", api_key="", api_key_env="DASHSCOPE_API_KEY", extra_headers={"X-Private": "private"},
        )
        await self.db.commit()
        with patch.object(config, "dashscope_api_key", ""), patch.object(
            service, "_request_json", new_callable=AsyncMock, return_value={"data": []},
        ) as remote:
            for operation in (service.discover_provider_models, service.test_provider_connection):
                with self.subTest(operation=operation.__name__):
                    await operation(self.db, "dashscope", base_url="https://draft.example/v1")
                    self.assertEqual(remote.call_args.args[0], "https://draft.example/v1")
                    self.assertEqual(remote.call_args.args[1], {})

            await service.update_model_provider(
                self.db,
                "dashscope",
                base_url="https://saved.example/v1",
                embedding_base_url="https://saved.example/v1/embeddings",
                rerank_base_url="https://saved.example/v1/reranks",
            )
        self.assertEqual(stored.base_url, "https://saved.example/v1")
        self.assertEqual(stored.embedding_base_url, "https://saved.example/v1/embeddings")
        self.assertEqual(stored.rerank_base_url, "https://saved.example/v1/reranks")
        self.assertEqual(stored.api_key, "")
        self.assertEqual(stored.api_key_env, "DASHSCOPE_API_KEY")
        self.assertEqual(stored.extra_headers, {})

    async def test_resolved_key_reference_requires_resubmission_when_urls_change(self):
        stored = await self.insert_provider("dashscope", api_key="", api_key_env="DASHSCOPE_API_KEY")
        await self.db.commit()
        original_urls = {
            "base_url": stored.base_url,
            "embedding_base_url": stored.embedding_base_url,
            "rerank_base_url": stored.rerank_base_url,
        }
        with patch.object(config, "dashscope_api_key", "fake-config-secret"), patch.object(
            service, "_request_json", new_callable=AsyncMock,
        ) as remote:
            for credential in ({}, {"api_key": "", "api_key_provided": True}):
                for field in original_urls:
                    with self.subTest(field=field, credential=credential), self.assertRaisesRegex(
                        ValueError, "重新提供 API Key",
                    ):
                        await service.update_model_provider(
                            self.db, "dashscope", **{**original_urls, field: "https://changed.example/v1"},
                            **credential,
                        )
                for operation in (service.discover_provider_models, service.test_provider_connection):
                    with self.subTest(operation=operation.__name__, credential=credential), self.assertRaisesRegex(
                        ValueError, "重新提供 API Key",
                    ):
                        await operation(self.db, "dashscope", base_url="https://changed.example/v1", **credential)
            remote.assert_not_called()
        self.assertEqual(stored.api_key, "")
        self.assertEqual(stored.api_key_env, "DASHSCOPE_API_KEY")
        self.assertEqual({field: getattr(stored, field) for field in original_urls}, original_urls)

    async def test_discovery_uses_draft_without_saving_and_filters_non_chat(self):
        await service.ensure_builtin_model_providers(self.db)
        transaction = self.session.begin()
        with patch.object(
            service,
            "_request_json",
            new_callable=AsyncMock,
            return_value={
                "data": [
                    {"id": "chat", "capabilities": {"chat": True, "vision": False, "tools": True}},
                    {"id": "unknown"},
                    {"id": "embed", "type": "embedding"},
                ]
            },
        ) as remote:
            result = await service.discover_provider_models(
                self.db,
                "dashscope",
                base_url="http://localhost:8000/v1",
                api_key="draft-secret",
                api_key_provided=True,
            )
        self.assertEqual([m["model_id"] for m in result], ["chat", "unknown"])
        self.assertCountEqual(result[0]["capabilities"], ["chat", "tools"])
        self.assertEqual(result[1]["capabilities"], [])
        self.assertEqual(remote.call_args.args[0], "http://localhost:8000/v1")
        self.assertEqual(remote.call_args.args[1], {"Authorization": "Bearer draft-secret"})
        self.assertTrue(transaction.is_active)
        self.assertEqual(len((await self.repository.get_model_provider_by_id("dashscope")).enabled_models), 9)

    async def test_probe_validates_unsaved_api_key_without_a_selected_model(self):
        await self.insert_provider(
            "dashscope",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            extra_headers={"X-Private": "private"},
        )
        await self.db.commit()
        transaction = self.session.begin()
        with patch.object(service, "_request_json", new_callable=AsyncMock, return_value={"data": []}) as remote:
            result = await service.test_provider_connection(
                self.db,
                "dashscope",
                base_url="http://localhost:8000/v1",
                api_key="new-key",
                api_key_provided=True,
            )
        self.assertTrue(result["success"])
        self.assertEqual(remote.call_args.args[0], "http://localhost:8000/v1")
        self.assertNotIn("X-Private", remote.call_args.args[1])
        self.assertEqual(remote.call_args.args[1]["Authorization"], "Bearer new-key")
        self.assertEqual(remote.call_args.args[2], "/models")
        self.assertNotIn("body", remote.call_args.kwargs)
        self.assertTrue(transaction.is_active)
        self.assertEqual((await self.repository.get_model_provider_by_id("dashscope")).api_key, "secret-key")

    async def test_probe_reports_rejected_api_key(self):
        await service.ensure_builtin_model_providers(self.db)
        transaction = self.session.begin()
        with patch.object(
            service,
            "_request_json",
            new_callable=AsyncMock,
            side_effect=service.ModelConnectionError("http_error", 401),
        ):
            result = await service.test_provider_connection(
                self.db,
                "deepseek",
                base_url="https://example.com/v1",
                api_key="bad-key",
                api_key_provided=True,
            )
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "http_error")
        self.assertEqual(result["status_code"], 401)
        self.assertTrue(transaction.is_active)

    async def test_model_routes_are_connected_and_require_authentication(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_db] = get_test_db
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            for method, path in (
                ("GET", "/api/models/providers"),
                ("POST", "/api/models/providers"),
                ("GET", "/api/models/providers/deepseek"),
                ("POST", "/api/models/providers/deepseek"),
                ("PUT", "/api/models/providers/deepseek"),
                ("DELETE", "/api/models/providers/deepseek"),
                ("POST", "/api/models/providers/deepseek/discover"),
                ("POST", "/api/models/providers/deepseek/test"),
            ):
                with self.subTest(path=path), patch.object(service, "_request_json", new_callable=AsyncMock) as remote:
                    response = await client.request(method, path)
                    self.assertEqual(response.status_code, 401)
                    remote.assert_not_called()
            response = await client.get("/api/models")
            self.assertEqual(response.status_code, 401)

    async def test_provider_list_and_details_share_safe_response_projection(self):
        mixed_models = [
            None,
            "ignored",
            {},
            {"model_id": 42},
            {"model_id": "", "private": "model-secret"},
            {"model_id": "org/model:latest", "capabilities": None, "private": "model-secret"},
            {"model_id": "embed", "category": "embedding", "capabilities": ["tools"]},
        ]
        stored = await self.insert_provider(
            "enabled",
            name="Enabled",
            base_url="https://example.com/v1/?version=1",
            embedding_base_url="https://example.com/vectorize/?version=2",
            rerank_base_url="https://example.com/reorder/",
            api_key="provider-secret",
            extra_headers={"X-Private": "header-secret"},
            enabled_models=mixed_models,
        )
        await self.insert_provider("disabled", api_key="", is_enabled=False, enabled_models=[])
        await self.db.commit()
        user = self.session.get(User, self.user_id)
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_user():
            return user

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_current_user] = get_test_user
        app.dependency_overrides[get_db] = get_test_db
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.get("/api/models/providers")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "success")
            providers = response.json()["data"]
            self.assertEqual([item["provider_id"] for item in providers], ["disabled", "enabled"])
            for item in providers:
                self.assertEqual(set(item), {
                    "provider_id", "name", "protocol", "base_url", "embedding_base_url",
                    "rerank_base_url", "api_key_env", "is_enabled", "has_api_key", "models",
                })
                detail = await client.get(f"/api/models/providers/{item['provider_id']}")
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json(), {"status": "success", "data": item})
                for secret in ("provider-secret", "header-secret", "model-secret"):
                    self.assertNotIn(secret, detail.text)
                    self.assertNotIn(secret, response.text)

        self.assertFalse(providers[0]["is_enabled"])
        self.assertFalse(providers[0]["has_api_key"])
        self.assertEqual(providers[0]["models"], [])
        self.assertTrue(providers[1]["is_enabled"])
        self.assertTrue(providers[1]["has_api_key"])
        self.assertEqual(providers[1]["base_url"], stored.base_url)
        self.assertEqual(providers[1]["embedding_base_url"], stored.embedding_base_url)
        self.assertEqual(providers[1]["rerank_base_url"], stored.rerank_base_url)
        self.assertEqual(providers[1]["models"], [
            {"model_id": "", "category": "chat", "capabilities": []},
            {"model_id": "org/model:latest", "category": "chat", "capabilities": []},
            {"model_id": "embed", "category": "embedding", "capabilities": ["tools"]},
        ])
        self.assertEqual(stored.enabled_models, mixed_models)
        self.assertEqual(stored.api_key, "provider-secret")

    async def test_provider_http_rejects_environment_name_writes(self):
        stored = await self.insert_provider("dashscope", api_key="saved-secret", api_key_env="DASHSCOPE_API_KEY")
        await self.db.commit()
        user = self.session.get(User, self.user_id)
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_user():
            return user

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_current_user] = get_test_user
        app.dependency_overrides[get_db] = get_test_db
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            with patch.object(service, "_request_json", new_callable=AsyncMock) as remote:
                for env_name in ("", "DASHSCOPE_API_KEY", "NEW_API_KEY"):
                    payload = {"provider_id": "custom", "api_key_env": env_name, "api_key": "draft-secret"}
                    for method, path in (
                        ("POST", "/api/models/providers"),
                        ("PUT", "/api/models/providers/dashscope"),
                        ("POST", "/api/models/providers/dashscope"),
                        ("POST", "/api/models/providers/dashscope/discover"),
                        ("POST", "/api/models/providers/dashscope/test"),
                    ):
                        with self.subTest(env_name=env_name, method=method, path=path):
                            response = await client.request(method, path, json=payload)
                            self.assertEqual(response.status_code, 422)
                            self.assertNotIn("draft-secret", response.text)
                remote.assert_not_called()
        self.assertEqual(stored.api_key, "saved-secret")
        self.assertEqual(stored.api_key_env, "DASHSCOPE_API_KEY")
        self.assertIsNone(await self.repository.get_model_provider_by_id("custom"))

    async def test_response_projection_preserves_provider_save_request_contract(self):
        user = self.session.get(User, self.user_id)
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_user():
            return user

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_current_user] = get_test_user
        app.dependency_overrides[get_db] = get_test_db
        payload = {
            "provider_id": "custom",
            "name": "Custom",
            "protocol": "openai_compatible",
            "base_url": "https://example.com/v1",
            "embedding_base_url": "https://example.com/vectorize/?version=1",
            "rerank_base_url": "https://example.com/reorder/",
            "api_key": "saved-secret",
            "is_enabled": True,
            "models": [{"model_id": "original", "capabilities": None, "metadata": "saved-only"}],
        }
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            created = await client.post("/api/models/providers", json=payload)
            self.assertEqual(created.status_code, 201)
            stored = await self.repository.get_model_provider_by_id("custom")
            self.assertEqual(stored.enabled_models, payload["models"])
            self.assertEqual(stored.api_key, "saved-secret")
            self.assertEqual(stored.api_key_env, "")

            detail = await client.get("/api/models/providers/custom")
            self.assertEqual(detail.status_code, 200)
            self.assertEqual(detail.json()["data"]["models"], [
                {"model_id": "original", "category": "chat", "capabilities": []},
            ])
            self.assertNotIn("saved-secret", detail.text)
            self.assertNotIn("saved-only", detail.text)
            self.assertEqual(stored.enabled_models, payload["models"])

            update = {
                "base_url": payload["base_url"],
                "embedding_base_url": payload["embedding_base_url"],
                "rerank_base_url": payload["rerank_base_url"],
                "is_enabled": False,
                "models": [{"model_id": "replacement", "metadata": "still-saved-only"}],
            }
            saved = await client.put("/api/models/providers/custom", json=update)
            self.assertEqual(saved.status_code, 200)
            detail = await client.get("/api/models/providers/custom")
            self.assertEqual(detail.status_code, 200)
            self.assertFalse(detail.json()["data"]["is_enabled"])
            self.assertTrue(detail.json()["data"]["has_api_key"])
            self.assertEqual(detail.json()["data"]["models"], [
                {"model_id": "replacement", "category": "chat", "capabilities": []},
            ])
            self.assertEqual(stored.enabled_models, update["models"])
            self.assertEqual(stored.api_key, "saved-secret")
            self.assertEqual(stored.name, "Custom")
            self.assertEqual(stored.protocol, "openai_compatible")
            self.assertEqual(detail.json()["data"]["api_key_env"], "")

            without_key = {key: value for key, value in payload.items() if key != "api_key"}
            without_key["provider_id"] = "without_key"
            created = await client.post("/api/models/providers", json=without_key)
            self.assertEqual(created.status_code, 201)
            detail = await client.get("/api/models/providers/without_key")
            self.assertEqual(detail.status_code, 200)
            self.assertFalse(detail.json()["data"]["has_api_key"])
            self.assertNotIn("api_key", detail.json()["data"])
            self.assertEqual(detail.json()["data"]["api_key_env"], "")
            self.assertEqual((await self.repository.get_model_provider_by_id("without_key")).api_key, "")

            for extra in ({"enabled_models": []}, {"unexpected": True}):
                with self.subTest(extra=extra):
                    invalid_create = {key: value for key, value in payload.items() if key != "models"}
                    invalid_create.update(extra)
                    rejected = await client.post("/api/models/providers", json=invalid_create)
                    self.assertEqual(rejected.status_code, 422)
                    invalid_update = {key: value for key, value in update.items() if key != "models"}
                    invalid_update.update(extra)
                    rejected = await client.put("/api/models/providers/custom", json=invalid_update)
                    self.assertEqual(rejected.status_code, 422)
            self.assertEqual(stored.enabled_models, update["models"])

    async def test_non_admin_can_read_save_discover_and_test_providers_without_key_leak(self):
        await service.ensure_builtin_model_providers(self.db)
        user = self.session.get(User, self.user_id)
        app = FastAPI()
        app.include_router(router, prefix="/api")

        async def get_test_user():
            return user

        async def get_test_db():
            return self.db

        app.dependency_overrides[get_current_user] = get_test_user
        app.dependency_overrides[get_db] = get_test_db
        payload = {
            "base_url": "https://api.deepseek.com/v1",
            "embedding_base_url": "",
            "rerank_base_url": "",
            "api_key": "test-key",
            "is_enabled": True,
            "models": [{"model_id": "deepseek-v4-pro", "category": "chat", "capabilities": []}],
        }
        with patch.object(config, "admin_emails", ""), patch.object(
            service,
            "_request_json",
            new_callable=AsyncMock,
            return_value={"data": [{"id": "deepseek-v4-pro"}]},
        ):
            self.assertFalse(is_admin_user(user))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://test",
            ) as client:
                response = await client.get("/api/models/providers")
                self.assertEqual(response.status_code, 200)
                providers_envelope = response.json()
                self.assertEqual(providers_envelope["status"], "success")
                self.assertEqual(len(providers_envelope["data"]), 5)
                for item in providers_envelope["data"]:
                    self.assertNotIn("api_key", item)

                response = await client.get("/api/models/providers/deepseek")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "success")
                body = response.json()["data"]
                self.assertNotIn("api_key", body)
                self.assertEqual(body["base_url"], "https://api.deepseek.com/v1")
                self.assertEqual(body["embedding_base_url"], "")
                self.assertEqual(body["rerank_base_url"], "")
                self.assertEqual(len(body["models"]), 2)

                response = await client.post("/api/models/providers/deepseek", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "success")
                self.assertTrue((await self.repository.get_model_provider_by_id("deepseek")).is_enabled)

                with patch.object(service, "get_async_redis_client", side_effect=OSError("no redis")):
                    catalog_resp = await client.get("/api/models?category=chat")
                self.assertEqual(catalog_resp.status_code, 200)
                catalog_body = catalog_resp.json()
                self.assertEqual(catalog_body["status"], "success")
                self.assertEqual(catalog_body["data"]["deepseek"]["provider_id"], "deepseek")
                self.assertEqual(catalog_body["data"]["deepseek"]["display_name"], "DeepSeek")
                self.assertEqual(
                    catalog_body["data"]["deepseek"]["models"],
                    [{"model_id": "deepseek-v4-pro", "category": "chat", "capabilities": []}],
                )
                self.assertNotIn("default_model", catalog_body["data"])

                response = await client.post("/api/models/providers/deepseek/discover", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "success")
                self.assertEqual(response.json()["data"][0]["model_id"], "deepseek-v4-pro")

                response = await client.post("/api/models/providers/deepseek/test", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "success")
                self.assertTrue(response.json()["data"]["success"])

                create_payload = {
                    "provider_id": "custom_claude",
                    "name": "Custom Claude",
                    "protocol": "anthropic",
                    "base_url": "https://api.anthropic.com",
                    "api_key": "sk-ant-123",
                    "is_enabled": True,
                    "models": [{"model_id": "claude-sonnet-5-5", "category": "chat", "capabilities": []}],
                }
                created = await client.post("/api/models/providers", json=create_payload)
                self.assertEqual(created.status_code, 201)
                self.assertEqual(created.json()["status"], "success")
                self.assertEqual(created.json()["data"]["provider_id"], "custom_claude")

                detail = await client.get("/api/models/providers/custom_claude")
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json()["status"], "success")
                detail_data = detail.json()["data"]
                self.assertEqual(detail_data["protocol"], "anthropic")
                self.assertNotIn("api_key", detail_data)
                self.assertTrue(detail_data["has_api_key"])

                dup = await client.post("/api/models/providers", json=create_payload)
                self.assertEqual(dup.status_code, 409)

                for bad_payload in (
                    {**create_payload, "provider_id": 123},
                    {**create_payload, "is_enabled": "true"},
                    {**create_payload, "models": None},
                    {**create_payload, "extra_setting": True},
                ):
                    bad_resp = await client.post("/api/models/providers", json=bad_payload)
                    self.assertEqual(bad_resp.status_code, 422)

                # PUT 更新时不传 name/protocol/api_key，应保留库内原值
                put_resp = await client.put(
                    "/api/models/providers/custom_claude",
                    json={
                        "base_url": "https://api.anthropic.com",
                        "is_enabled": False,
                        "models": [{"model_id": "claude-opus-5-5", "category": "chat", "capabilities": []}],
                    },
                )
                self.assertEqual(put_resp.status_code, 200)
                updated_row = await self.repository.get_model_provider_by_id("custom_claude")
                self.assertEqual(updated_row.protocol, "anthropic")
                self.assertEqual(updated_row.name, "Custom Claude")
                self.assertEqual(updated_row.api_key, "sk-ant-123")
                self.assertFalse(updated_row.is_enabled)

                missing_put = await client.put(
                    "/api/models/providers/missing",
                    json={"base_url": "https://example.com/v1"},
                )
                self.assertEqual(missing_put.status_code, 404)

                del_resp = await client.delete("/api/models/providers/custom_claude")
                self.assertEqual(del_resp.status_code, 200)
                self.assertEqual((await client.get("/api/models/providers/custom_claude")).status_code, 404)
                self.assertEqual((await client.delete("/api/models/providers/custom_claude")).status_code, 404)

    async def test_null_key_database_failure_rolls_back(self):
        await self.insert_provider("deepseek")
        await self.db.commit()
        with self.assertRaisesRegex(RuntimeError, "更新模型供应商失败"):
            await service.update_model_provider(
                self.db,
                "deepseek",
                base_url="http://localhost/v1",
                api_key=None,
                api_key_provided=True,
            )
        self.assertFalse(self.session.in_transaction())
        saved = await self.repository.get_model_provider_by_id("deepseek")
        self.assertEqual(saved.api_key, "secret-key")
