"""平台 Provider 所有权及共享配置。"""

from backend.infrastructure.database.models import ModelProvider, User
from backend.services.model_service.repository import ModelProviderRepository
from test.support.sqlite import SQLiteModelTestCase


class ModelGlobalProviderTest(SQLiteModelTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.insert_provider(
            "deepseek",
            name="Shared",
            base_url="https://example.com/v1",
            api_key="shared-key",
            is_enabled=True,
            enabled_models=[{"model_id": "chat", "category": "chat", "capabilities": []}],
        )
        await self.db.commit()

    async def test_repositories_share_global_configuration_and_deletion(self):
        other = ModelProviderRepository(self.db)
        provider = await other.get_model_provider_by_id("deepseek")
        self.assertEqual(provider.name, "Shared")
        await other.get_model_config_by_spec("deepseek:chat")
        await self.repository.delete_model_provider("deepseek")
        await self.db.commit()
        self.assertIsNone(await other.get_model_provider_by_id("deepseek"))

    async def test_deleting_user_does_not_delete_or_modify_provider(self):
        self.session.delete(self.session.get(User, 1))
        self.session.commit()
        provider = await self.repository.get_model_provider_by_id("deepseek")
        self.assertEqual(provider.api_key, "shared-key")
        self.assertEqual(provider.name, "Shared")
        self.assertNotIn("user_id", ModelProvider.__table__.columns)
        self.assertEqual([column.name for column in ModelProvider.__table__.primary_key], ["provider_id"])

    async def test_repository_rejects_identity_changes(self):
        with self.assertRaises(ValueError):
            await self.repository.update_model_provider("deepseek", provider_id="other")
