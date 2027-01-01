"""用真实 SQLite 事务验证仓储；异步 Session 方法桥接至同步测试 Session。"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import ModelProvider
from test.support.sqlite import SQLiteModelTestCase


class ModelProviderRepositoryTest(SQLiteModelTestCase):
    async def test_crud_persists_replaced_json_and_filters_enabled(self):
        await self.insert_provider()
        await self.insert_provider("disabled", is_enabled=False)
        await self.db.commit()
        self.assertEqual(["disabled", "local"], [p.provider_id for p in await self.repository.list_model_providers()])
        self.assertEqual(["local"], [p.provider_id for p in await self.repository.list_model_providers(enabled_only=True)])
        fetched = await self.repository.get_model_provider_by_id("local")
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.name, "Local")
        replacement = [{"model_id": "org/new-model", "category": "chat", "capabilities": []}]
        updated = await self.repository.update_model_provider("local", enabled_models=replacement)
        self.assertIsNotNone(updated)
        self.assertIsNone(await self.repository.update_model_provider("missing", name="Nope"))
        await self.db.commit()
        with Session(self.engine) as verifier:
            saved = verifier.get(ModelProvider, "local")
            self.assertEqual(saved.enabled_models, replacement)
            self.assertIsNotNone(saved.created_at)
        self.assertTrue(await self.repository.delete_model_provider("local"))
        self.assertFalse(await self.repository.delete_model_provider("missing"))
        await self.db.commit()
        self.assertIsNone(await self.repository.get_model_provider_by_id("local"))
        self.assertEqual(1, len(await self.repository.list_model_providers()))

    async def test_get_model_config_by_spec_validates_format_existence_enabled_and_category(self):
        await self.insert_provider(
            "local",
            enabled_models=[
                {"model_id": "org/qwen3:8b", "category": "chat", "capabilities": []},
                {"model_id": "bge-m3", "category": "embedding", "capabilities": []},
            ],
        )
        await self.insert_provider(
            "disabled",
            is_enabled=False,
            enabled_models=[{"model_id": "m1", "category": "chat", "capabilities": []}],
        )
        await self.db.commit()

        provider, model = await self.repository.get_model_config_by_spec(
            model_spec="local:org/qwen3:8b", category="chat"
        )
        self.assertEqual(provider.provider_id, "local")
        self.assertEqual(model["model_id"], "org/qwen3:8b")

        _, emb = await self.repository.get_model_config_by_spec("local:bge-m3", category="embedding")
        self.assertEqual(emb["category"], "embedding")

        for invalid in ("local", "local/model"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                await self.repository.get_model_config_by_spec(invalid)

        for missing in ("unknown:model", "local:missing", ":model", "local:", " local:m"):
            with self.subTest(missing=missing), self.assertRaises(LookupError):
                await self.repository.get_model_config_by_spec(missing)

        with self.assertRaisesRegex(ValueError, "停用"):
            await self.repository.get_model_config_by_spec("disabled:m1")
        disabled_provider, _ = await self.repository.get_model_config_by_spec("disabled:m1", require_enabled=False)
        self.assertEqual(disabled_provider.provider_id, "disabled")

        with self.assertRaisesRegex(ValueError, "模型类型不匹配"):
            await self.repository.get_model_config_by_spec("local:bge-m3", category="chat")

    async def test_duplicate_provider_is_rejected_by_database(self):
        await self.insert_provider()
        await self.db.commit()
        with self.assertRaises(IntegrityError):
            await self.insert_provider()
        await self.db.rollback()
        self.assertEqual(1, len(await self.repository.list_model_providers()))

    async def test_rollback_discards_insert_and_get_refreshes_identity_map(self):
        await self.insert_provider("discard")
        await self.db.rollback()
        self.assertIsNone(await self.repository.get_model_provider_by_id("discard"))
        original = await self.insert_provider()
        await self.db.commit()
        with Session(self.engine) as writer:
            saved = writer.scalar(select(ModelProvider).where(ModelProvider.provider_id == "local"))
            saved.is_enabled = False
            writer.commit()
        refreshed = await self.repository.get_model_provider_by_id("local")
        self.assertIs(original, refreshed)
        self.assertFalse(refreshed.is_enabled)
