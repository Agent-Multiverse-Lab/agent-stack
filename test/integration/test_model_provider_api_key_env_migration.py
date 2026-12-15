"""验证凭据字段拆分时的旧数据搬迁与降级保留行为。"""

import importlib.util
import unittest
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

from test import PROJECT_ROOT


class ModelProviderApiKeyEnvMigrationTest(unittest.TestCase):
    def setUp(self):
        root = PROJECT_ROOT
        path = root / "migrate/versions/0038_model_provider_api_key_env.py"
        spec = importlib.util.spec_from_file_location("api_key_env_migration", path)
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.engine = sa.create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.connection = self.engine.connect()
        self.addCleanup(self.connection.close)
        self.connection.exec_driver_sql(
            "CREATE TABLE model_provider (provider_id TEXT PRIMARY KEY, api_key TEXT NOT NULL, name TEXT)"
        )
        operations = patch.object(self.migration, "op", Operations(MigrationContext.configure(self.connection)))
        operations.start()
        self.addCleanup(operations.stop)

    def test_upgrade_moves_only_known_builtin_values_and_downgrade_restores_them(self):
        originals = [
            ("deepseek", "DEEPSEEK_API_KEY", "DeepSeek"),
            ("dashscope", "DASHSCOPE_API_KEY", "Qwen"),
            ("openai", "sk-custom", "Renamed"),
            ("anthropic", "ANTHROPIC_API_KEY", "Anthropic"),
            ("gemini", "GEMINI_API_KEY", "Gemini"),
            ("uppercase", "ABC123", "Uppercase literal"),
            ("custom", "OPENAI_API_KEY", "Environment-shaped literal"),
            ("empty", "", "Empty"),
        ]
        self.connection.exec_driver_sql("INSERT INTO model_provider VALUES (?, ?, ?)", originals)
        self.migration.upgrade()
        rows = self.connection.exec_driver_sql(
            "SELECT provider_id, api_key, name, api_key_env FROM model_provider"
        ).all()
        migrated = {"deepseek", "dashscope", "anthropic", "gemini"}
        self.assertEqual(rows, [
            (provider_id, "" if provider_id in migrated else key, name, key if provider_id in migrated else "")
            for provider_id, key, name in originals
        ])
        self.connection.exec_driver_sql(
            "INSERT INTO model_provider (provider_id, api_key, name) VALUES ('new', '', 'New')"
        )
        self.assertEqual(self.connection.exec_driver_sql(
            "SELECT api_key_env FROM model_provider WHERE provider_id = 'new'"
        ).scalar_one(), "")
        self.migration.downgrade()
        self.assertEqual(
            self.connection.exec_driver_sql("SELECT * FROM model_provider").all(),
            originals + [("new", "", "New")],
        )

    def test_downgrade_preserves_both_values_on_conflict(self):
        self.connection.exec_driver_sql("INSERT INTO model_provider VALUES ('custom', 'literal-key', 'Custom')")
        self.migration.upgrade()
        self.connection.exec_driver_sql("UPDATE model_provider SET api_key_env = 'CUSTOM_API_KEY'")
        with self.assertRaisesRegex(RuntimeError, "同时配置"):
            self.migration.downgrade()
        self.assertEqual(self.connection.exec_driver_sql(
            "SELECT api_key, api_key_env FROM model_provider"
        ).one(), ("literal-key", "CUSTOM_API_KEY"))

    def test_migration_continues_the_existing_head(self):
        scripts = ScriptDirectory(str(PROJECT_ROOT / "migrate"))
        self.assertEqual(len(scripts.get_heads()), 1)
        self.assertIn(self.migration.revision, {step.revision for step in scripts.walk_revisions()})
        self.assertEqual(scripts.get_revision("0039_skill_installation").down_revision, self.migration.revision)
        self.assertEqual(scripts.get_revision("0039_task_service_schedules").down_revision, self.migration.revision)
        self.assertEqual(self.migration.down_revision, "0037_request_dispatch_lifecycle")
