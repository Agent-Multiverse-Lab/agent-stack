"""Chat / Embedding / Rerank 协议工厂与模型加载入口测试。"""

import json
import os
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from backend.configs import config as sys_config
from backend.configs.config import Config
from backend.services.model_service.model_provider import chat as chat_module
from backend.services.model_service.model_provider import embedding as embedding_module
from backend.services.model_service.model_provider.chat import build_chat_model, load_chat_model
from backend.services.model_service.model_provider.embedding import HttpEmbeddings, build_embedding_model, load_embedding_model
from backend.services.model_service.model_provider.reranker import HttpReranker, load_reranker
from backend.services.model_service.presets import MODEL_PROVIDER_PRESETS
from backend.services.model_service.repository import session_context as _unused_session_context  # noqa: F401
from test.support.sqlite import SQLiteModelTestCase


class ModelProtocolFactoryTest(unittest.TestCase):
    def test_other_chat_protocols_default_to_openai_compatible(self):
        cases = (
            ("openai_compatible", "gpt-5.6-sol"),
            ("openai_compatible", "deepseek-v4-pro"),
            ("openai_compatible", "org/custom-model:latest"),
            ("openai_compatible", "claude-sonnet-4-6"),
            ("openai_compatible", "gemini-2.5-pro"),
            ("openai", "gpt-5.6-sol"),
            ("deepseek", "deepseek-v4-pro"),
            ("dashscope", "qwen3.8-max"),
            ("custom", "org/custom-model:latest"),
            ("unknown", "unrecognized-model"),
        )
        for protocol, model_id in cases:
            with (
                self.subTest(protocol=protocol, model_id=model_id),
                patch.object(chat_module, "ChatOpenAI", return_value=object()) as openai_cls,
                patch.object(chat_module, "ChatAnthropic") as claude_cls,
                patch.object(chat_module, "ChatGoogleGenerativeAI") as gemini_cls,
            ):
                res = build_chat_model(
                    protocol=protocol,
                    model_id=model_id,
                    api_key="sk-test",
                    base_url="https://example.com/v1",
                    extra_headers={"X-Tenant": "t1"},
                )
                self.assertIs(res, openai_cls.return_value)
                openai_cls.assert_called_once_with(
                    model=model_id,
                    api_key="sk-test",
                    base_url="https://example.com/v1",
                    default_headers={"X-Tenant": "t1"},
                )
                claude_cls.assert_not_called()
                gemini_cls.assert_not_called()

    def test_anthropic_and_gemini_keep_dedicated_chat_models(self):
        with patch("backend.services.model_service.model_provider.chat.ChatAnthropic", return_value=object()) as claude_cls:
            res = build_chat_model(
                protocol="anthropic",
                model_id="claude-sonnet-4-6",
                api_key="sk-ant",
                base_url="https://api.anthropic.com",
                extra_headers={"X-Tenant": "t2"},
            )
            self.assertIs(res, claude_cls.return_value)
            claude_cls.assert_called_once_with(
                model="claude-sonnet-4-6",
                api_key="sk-ant",
                base_url="https://api.anthropic.com",
                default_headers={"X-Tenant": "t2"},
            )

        with patch("backend.services.model_service.model_provider.chat.ChatGoogleGenerativeAI", return_value=object()) as gemini_cls:
            res = build_chat_model(
                protocol="gemini",
                model_id="gemini-2.5-pro",
                api_key="AIza-key",
                base_url="https://generativelanguage.googleapis.com",
                extra_headers={"X-Tenant": "t3"},
            )
            self.assertIs(res, gemini_cls.return_value)
            gemini_cls.assert_called_once_with(
                model="gemini-2.5-pro",
                api_key="AIza-key",
                base_url="https://generativelanguage.googleapis.com",
                additional_headers={"X-Tenant": "t3"},
            )


class HttpEmbeddingsTest(unittest.IsolatedAsyncioTestCase):
    async def test_openai_compatible_and_gemini_http_embeddings(self):
        captured: list[dict] = []

        async def openai_handler(request: httpx.Request) -> httpx.Response:
            captured.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content)})
            return httpx.Response(200, json={"data": [{"index": 1, "embedding": [0.2, 0.3]}, {"index": 0, "embedding": [0.1, 0.4]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(openai_handler)) as client:
            emb = HttpEmbeddings(
                model="text-embedding-3-small",
                api_key="sk-open",
                base_url="https://api.openai.com/v1/embeddings",
                client=client,
            )
            vectors = await emb.aembed_documents(["a", "b"])
        self.assertEqual(vectors, [[0.1, 0.4], [0.2, 0.3]])
        self.assertEqual(captured[0]["url"], "https://api.openai.com/v1/embeddings")
        self.assertEqual(captured[0]["headers"]["authorization"], "Bearer sk-open")

        async def gemini_handler(request: httpx.Request) -> httpx.Response:
            captured.append({"url": str(request.url), "headers": dict(request.headers), "body": json.loads(request.content)})
            return httpx.Response(200, json={"embeddings": [{"values": [0.5, 0.6]}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(gemini_handler)) as client:
            emb = HttpEmbeddings(
                model="gemini-embedding-001",
                api_key="AIza-key",
                base_url="https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents",
                client=client,
            )
            vector = await emb.aembed_query("hello")
        self.assertEqual(vector, [0.5, 0.6])
        self.assertEqual(captured[1]["url"], "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents")
        self.assertEqual(captured[1]["headers"]["x-goog-api-key"], "AIza-key")
        self.assertEqual(
            captured[1]["body"],
            {"requests": [{"model": "models/gemini-embedding-001", "content": {"parts": [{"text": "hello"}]}}]},
        )

    async def test_async_posts_to_complete_urls_unchanged(self):
        for url in (
            "https://example.com/custom/vectorize/?api-version=preview",
            "https://example.com/v1/embeddings",
        ):
            with self.subTest(url=url):
                captured: list[httpx.Request] = []

                async def handler(request: httpx.Request) -> httpx.Response:
                    captured.append(request)
                    return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    emb = HttpEmbeddings(model="custom", api_key="key", base_url=url, client=client)
                    self.assertEqual(await emb.aembed_query("hello"), [0.1, 0.2])

                self.assertEqual([(request.method, str(request.url)) for request in captured], [("POST", url)])
                self.assertEqual(json.loads(captured[0].content), {"model": "custom", "input": ["hello"]})

    def test_sync_factory_posts_to_complete_urls_unchanged(self):
        for url in (
            "https://example.com/custom/vectorize/?api-version=preview",
            "https://example.com/v1/embeddings",
        ):
            with self.subTest(url=url):
                captured: list[httpx.Request] = []

                def handler(request: httpx.Request) -> httpx.Response:
                    captured.append(request)
                    return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

                client = httpx.Client(transport=httpx.MockTransport(handler))
                with patch.object(embedding_module.httpx, "Client", return_value=client):
                    emb = build_embedding_model(model_id="custom", api_key="key", base_url=url)
                    self.assertEqual(emb.embed_query("hello"), [0.1, 0.2])

                self.assertEqual([(request.method, str(request.url)) for request in captured], [("POST", url)])
                self.assertEqual(json.loads(captured[0].content), {"model": "custom", "input": ["hello"]})


class ModelLoaderTest(SQLiteModelTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.insert_provider(
            "dashscope",
            name="Qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
            rerank_base_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
            protocol="openai_compatible",
            api_key="sk-ds",
            extra_headers={"X-Private": "secret-header"},
            is_enabled=True,
            enabled_models=[
                {"model_id": "qwen3.8-max", "category": "chat", "capabilities": []},
                {"model_id": "text-embedding-v4", "category": "embedding", "capabilities": []},
                {"model_id": "qwen3-rerank", "category": "rerank", "capabilities": []},
            ],
        )
        await self.db.commit()

    async def test_loaders_resolve_preset_api_key_without_rewriting_saved_config(self):
        preset = next(item for item in MODEL_PROVIDER_PRESETS if item.provider_id == "dashscope")
        with TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            dotenv_path = Path(directory) / ".env"
            dotenv_path.write_text("DASHSCOPE_API_KEY=sk-test-dotenv\n", encoding="utf-8")
            dotenv_config = Config(_env_file=dotenv_path)
            self.assertEqual(dotenv_config.dashscope_api_key, "sk-test-dotenv")
            cases = (
                ("process", {"DASHSCOPE_API_KEY": "sk-test-process"}, "", "sk-test-process"),
                ("dotenv", {}, "", "sk-test-dotenv"),
                ("empty-process", {"DASHSCOPE_API_KEY": ""}, "", ""),
                ("literal", {"DASHSCOPE_API_KEY": "sk-test-process"}, "sk-test-literal", "sk-test-literal"),
                ("uppercase-literal", {}, "UNKNOWN_LITERAL_TEST_KEY", "UNKNOWN_LITERAL_TEST_KEY"),
                ("env-shaped-literal", {"DASHSCOPE_API_KEY": "sk-test-process"}, "DASHSCOPE_API_KEY", "DASHSCOPE_API_KEY"),
            )
            for source, environment, stored_key, expected_key in cases:
                with (
                    self.subTest(source=source),
                    patch.dict(os.environ, environment, clear=True),
                    patch.object(sys_config, "dashscope_api_key", Config(_env_file=dotenv_path).dashscope_api_key),
                    patch.object(chat_module, "ChatOpenAI", return_value=object()) as chat_cls,
                ):
                    await self.repository.update_model_provider(
                        "dashscope", api_key=stored_key, api_key_env=preset.api_key_env
                    )
                    await self.db.commit()

                    await load_chat_model(provider_id="dashscope", model_id="qwen3.8-max", db=self.db)
                    embedding = await load_embedding_model("dashscope:text-embedding-v4", db=self.db)
                    self.assertEqual(chat_cls.call_args.kwargs["api_key"], expected_key)
                    self.assertEqual(embedding.api_key, expected_key)
                    if expected_key:
                        reranker = await load_reranker("dashscope:qwen3-rerank", db=self.db)
                        self.assertEqual(reranker.api_key, expected_key)
                    else:
                        with self.assertRaisesRegex(ValueError, "未配置 Rerank API Key"):
                            await load_reranker("dashscope:qwen3-rerank", db=self.db)
                    saved = await self.repository.get_model_provider_by_id("dashscope")
                    self.assertEqual(saved.api_key, stored_key)
                    self.assertEqual(saved.api_key_env, preset.api_key_env)
                    self.assertFalse(self.session.dirty)

    async def test_loaders_ignore_saved_environment_names_for_builtin_and_custom_providers(self):
        builtin = await self.repository.get_model_provider_by_id("dashscope")
        await self.insert_provider("custom", enabled_models=list(builtin.enabled_models))
        for provider_id, stored_key, expected in (
            ("dashscope", "", "sk-builtin"),
            ("custom", "", ""),
            ("custom", "sk-custom", "sk-custom"),
        ):
            with (
                self.subTest(provider_id=provider_id, stored_key=stored_key),
                patch.object(sys_config, "dashscope_api_key", "sk-builtin"),
                patch.object(sys_config, "openai_api_key", "sk-unrelated"),
                patch.object(chat_module, "ChatOpenAI", return_value=object()) as chat_cls,
            ):
                await self.repository.update_model_provider(
                    provider_id, api_key=stored_key, api_key_env="OPENAI_API_KEY",
                )
                await self.db.commit()
                await load_chat_model(provider_id=provider_id, model_id="qwen3.8-max", db=self.db)
                embedding = await load_embedding_model(f"{provider_id}:text-embedding-v4", db=self.db)
                self.assertEqual(chat_cls.call_args.kwargs["api_key"], expected)
                self.assertEqual(embedding.api_key, expected)
                if expected:
                    reranker = await load_reranker(f"{provider_id}:qwen3-rerank", db=self.db)
                    self.assertEqual(reranker.api_key, expected)
                else:
                    with self.assertRaisesRegex(ValueError, "未配置 Rerank API Key"):
                        await load_reranker(f"{provider_id}:qwen3-rerank", db=self.db)
                self.assertFalse(self.session.dirty)

    async def test_load_chat_model_preserves_custom_model_id_for_openai_compatible(self):
        await self.insert_provider(
            "custom",
            enabled_models=[
                {"model_id": "org/custom-model:latest", "category": "chat", "capabilities": []},
            ],
        )
        await self.db.commit()

        with patch.object(chat_module, "ChatOpenAI", return_value=object()) as chat_cls:
            chat = await load_chat_model(provider_id="custom", model_id="org/custom-model:latest", db=self.db)

        self.assertIs(chat, chat_cls.return_value)
        chat_cls.assert_called_once_with(
            model="org/custom-model:latest",
            api_key="secret-key",
            base_url="http://localhost:11434/v1",
            default_headers={},
        )

    async def test_loaders_preserve_configured_url_selection(self):
        fallback_url = "https://example.com/configured/?version=1"
        embedding_url = "https://example.com/vectorize/?version=2"
        rerank_url = "https://example.com/reorder/?version=3"
        env_url = "https://example.com/env-rerank/?version=4"
        cases = (
            (embedding_url, rerank_url, env_url, embedding_url, rerank_url),
            ("", "", env_url, fallback_url, env_url),
            ("", "", "", fallback_url, fallback_url),
        )
        for embed_config, rerank_config, env_config, expected_embed, expected_rerank in cases:
            with self.subTest(embedding=embed_config, rerank=rerank_config, env=env_config):
                await self.repository.update_model_provider(
                    "dashscope",
                    base_url=fallback_url,
                    embedding_base_url=embed_config,
                    rerank_base_url=rerank_config,
                )
                await self.db.commit()
                with patch.object(sys_config, "dashscope_rerank_url", env_config):
                    emb = await load_embedding_model("dashscope:text-embedding-v4", db=self.db)
                    reranker = await load_reranker("dashscope:qwen3-rerank", db=self.db)
                self.assertEqual(emb.base_url, expected_embed)
                self.assertEqual(reranker.base_url, expected_rerank)
                saved = await self.repository.get_model_provider_by_id("dashscope")
                self.assertEqual((saved.embedding_base_url, saved.rerank_base_url), (embed_config, rerank_config))

        await self.insert_provider(
            "custom",
            base_url=fallback_url,
            enabled_models=[{"model_id": "rerank", "category": "rerank", "capabilities": []}],
        )
        await self.db.commit()
        with patch.object(sys_config, "dashscope_rerank_url", env_url):
            reranker = await load_reranker("custom:rerank", db=self.db)
        self.assertEqual(reranker.base_url, fallback_url)

    async def test_get_config_and_load_three_categories_with_mismatch_guard(self):
        await self.repository.get_model_config_by_spec("dashscope:qwen3.8-max", category="chat")
        await self.repository.get_model_config_by_spec("dashscope:text-embedding-v4", category="embedding")
        await self.repository.get_model_config_by_spec("dashscope:qwen3-rerank", category="rerank")

        with self.assertRaisesRegex(ValueError, "模型类型不匹配"):
            await self.repository.get_model_config_by_spec("dashscope:text-embedding-v4", category="chat")

        with patch("backend.services.model_service.model_provider.chat.ChatOpenAI", return_value=object()) as chat_cls:
            chat = await load_chat_model(provider_id="dashscope", model_id="qwen3.8-max", db=self.db)
            self.assertIs(chat, chat_cls.return_value)

        emb = await load_embedding_model("dashscope:text-embedding-v4", db=self.db)
        self.assertIsInstance(emb, HttpEmbeddings)
        self.assertEqual(emb.base_url, "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings")

        reranker = await load_reranker("dashscope:qwen3-rerank", db=self.db)
        self.assertIsInstance(reranker, HttpReranker)
        self.assertEqual(reranker.base_url, "https://dashscope.aliyuncs.com/compatible-api/v1/reranks")

    async def test_load_chat_model_uses_session_context_and_rejects_disabled_provider(self):
        @asynccontextmanager
        async def fake_session_context():
            yield self.db

        model = object()
        with (
            patch("backend.services.model_service.repository.session_context", fake_session_context),
            patch.object(chat_module, "build_chat_model", return_value=model) as create_model,
        ):
            self.assertIs(await load_chat_model(provider_id="dashscope", model_id="qwen3.8-max"), model)
            self.assertEqual(create_model.call_args.kwargs["model_id"], "qwen3.8-max")
            self.assertEqual(create_model.call_args.kwargs["protocol"], "openai_compatible")
            self.assertEqual(create_model.call_args.kwargs["extra_headers"], {"X-Private": "secret-header"})

            await self.repository.update_model_provider("dashscope", is_enabled=False)
            await self.db.commit()
            with self.assertRaisesRegex(ValueError, "供应商已停用"):
                await load_chat_model(provider_id="dashscope", model_id="qwen3.8-max")
            create_model.assert_called_once()
