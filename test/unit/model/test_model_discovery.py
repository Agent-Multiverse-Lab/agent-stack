"""模型发现与目录投影的能力白名单归一化单元测试。"""

import unittest
from unittest.mock import AsyncMock, patch

from backend.services.model_service import service


class ModelDiscoveryCapabilitiesTest(unittest.IsolatedAsyncioTestCase):
    def test_normalize_capabilities_maps_aliases_and_filters_unknown_tags(self) -> None:
        self.assertEqual(
            service._normalize_capabilities(
                ["chat", "vision", "function_calling", "completion", "json_mode"],
            ),
            ["chat", "vision", "tools"],
        )
        self.assertEqual(
            service._normalize_capabilities(
                {
                    "chat": True,
                    "vision": False,
                    "function_calling": True,
                    "completion": True,
                    "json_mode": True,
                    "thinking": True,
                },
            ),
            ["chat", "reasoning", "tools"],
        )
        self.assertEqual(
            service._normalize_capabilities(["completion", "json_mode", "structured_outputs"]),
            [],
        )
        self.assertEqual(
            service._normalize_capabilities(["VIDEO", " chat ", "tool_use", "tools", "extended_thinking"]),
            ["chat", "reasoning", "tools", "video"],
        )
        for invalid in (None, 123, "chat", [None, 42, "unknown"]):
            with self.subTest(raw=invalid):
                self.assertEqual(service._normalize_capabilities(invalid), [])

    async def test_discover_config_models_sanitizes_openai_and_anthropic_capabilities(self) -> None:
        openai_config = {
            "protocol": "openai_compatible",
            "base_url": "https://provider.example/v1",
            "extra_headers": {},
            "api_key": "sk-test",
            "api_key_env": "",
        }
        payload = {
            "data": [
                {
                    "id": "mixed-list",
                    "capabilities": ["completion", "function_calling", "vision", "json_mode"],
                },
                {
                    "id": "mixed-dict",
                    "capabilities": {
                        "completion": True,
                        "json_mode": True,
                        "tool_calling": True,
                        "reasoning": False,
                    },
                },
                {
                    "id": "unknown-only",
                    "capabilities": ["completion", "json_mode", "streaming"],
                },
                {
                    "id": "all-supported",
                    "capabilities": ["video", "audio", "code", "tools", "reasoning", "vision", "chat"],
                },
                {
                    "id": "embed-only",
                    "type": "embedding",
                },
            ]
        }
        with patch.object(service, "_request_json", new=AsyncMock(return_value=payload)):
            discovered = await service._discover_config_models(openai_config)

        by_id = {item["model_id"]: item["capabilities"] for item in discovered}
        self.assertEqual(
            by_id,
            {
                "all-supported": ["chat", "vision", "reasoning", "tools", "code", "audio", "video"],
                "mixed-dict": ["tools"],
                "mixed-list": ["vision", "tools"],
                "unknown-only": [],
            },
        )

        anthropic_config = {
            "protocol": "anthropic",
            "base_url": "https://api.anthropic.com",
            "extra_headers": {},
            "api_key": "sk-ant",
            "api_key_env": "",
        }
        anthropic_payload = {
            "data": [
                {
                    "id": "claude-test",
                    "capabilities": ["extended_thinking", "tool_use", "prompt_caching"],
                }
            ]
        }
        with patch.object(service, "_request_json", new=AsyncMock(return_value=anthropic_payload)):
            anthropic_models = await service._discover_config_models(anthropic_config)

        self.assertEqual(
            anthropic_models,
            [{"model_id": "claude-test", "category": "chat", "capabilities": ["reasoning", "tools"]}],
        )

    def test_default_chat_model_is_first_without_changing_cached_models(self) -> None:
        catalog = {
            provider: {
                "provider_id": provider,
                "display_name": provider,
                "models": [
                    {"model_id": name, "category": "chat", "capabilities": []}
                    for name in ("first", "second")
                ],
            }
            for provider in ("one", "two")
        }
        with patch.object(service.config, "default_chat_model", "two:second"):
            result = service._filter_catalog(catalog, "chat")
        self.assertEqual(list(result), ["two", "one"])
        self.assertEqual([m["model_id"] for m in result["two"]["models"]], ["second", "first"])
        self.assertEqual(catalog["two"]["models"][0]["model_id"], "first")
        with patch.object(service.config, "default_chat_model", "two:missing"):
            self.assertEqual(list(service._filter_catalog(catalog, "chat")), ["one", "two"])

    def test_filter_catalog_normalizes_legacy_cached_capabilities(self) -> None:
        catalog = {
            "custom": {
                "provider_id": "custom",
                "display_name": "Custom",
                "models": [
                    {
                        "model_id": "legacy-model",
                        "category": "chat",
                        "capabilities": ["function_calling", "completion", "json_mode", "vision"],
                    }
                ],
            }
        }
        filtered = service._filter_catalog(catalog, "chat")
        self.assertEqual(
            filtered["custom"]["models"][0]["capabilities"],
            ["vision", "tools"],
        )


if __name__ == "__main__":
    unittest.main()
