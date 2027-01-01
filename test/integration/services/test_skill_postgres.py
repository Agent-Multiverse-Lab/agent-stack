"""真实 PostgreSQL 行锁、同名竞争和版本恢复，使用隔离 schema。"""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.configs import config
from backend.infrastructure.database.models import Agent, Skill, SkillAgent, SkillInstallDraft, SkillVersion, User
from backend.services.extension_service.skills.service import SkillConflict, SkillInstall, SkillPatch, SkillService
from test.support.schema import create_test_tables


@unittest.skipUnless(os.environ.get("RUN_MIGRATION_TEST") == "1", "需要独立的 PostgreSQL 测试实例")
class SkillPostgresTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.addCleanup(setattr, config, "save_dir", config.save_dir)
        config.save_dir = self.enterContext(tempfile.TemporaryDirectory())
        schema = "test_skill_" + uuid4().hex
        engine = create_async_engine(config.database_url, connect_args={"server_settings": {"search_path": schema}})
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))

        async def drop_schema():
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        self.addAsyncCleanup(drop_schema)
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.user = SimpleNamespace(uid="alice", email="alice@example.com")

    async def test_concurrent_installs_and_compare_and_swap(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(create_test_tables, User, Agent, Skill, SkillAgent, SkillInstallDraft)
        async with self.sessions.begin() as db:
            db.add_all(
                [
                    User(uid="alice", email=self.user.email, password_hash="-"),
                    Agent(slug="leader", name="Main", backend_id="LeaderAgent"),
                ]
            )

        async def install():
            async with self.sessions() as db:
                service = SkillService(db)
                draft = await service.prepare(self.user, "SKILL.md", b"---\nname: demo\ndescription: Check\n---\nbody")
                return await service.install(self.user, draft.id, SkillInstall(agent_slugs=["leader"]), shared=False)

        async def update(revision, value):
            async with self.sessions() as db:
                return await SkillService(db).update(
                    self.user, "demo", SkillPatch(expected_revision=revision, enabled=value)
                )

        results = await asyncio.gather(install(), install(), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, SkillConflict) for r in results), 1, results)
        current = next(r for r in results if not isinstance(r, Exception))

        async def refresh():
            async with self.sessions.begin() as db:
                runtime = await SkillService(db).prepare_for_run(uid="alice", thread_id="t", agent_slug="leader")
                return runtime.root

        views = await asyncio.gather(refresh(), refresh(), refresh())
        self.assertEqual(len(set(views)), 1)
        manifest = Path(views[0]) / "demo/SKILL.md"
        self.assertIn("body", manifest.read_text())
        # 模拟发布目录后、索引替换前发生中断。撤权仍须移除磁盘上的副本。
        Path(views[0]).with_suffix(".json").write_text("{}")
        results = await asyncio.gather(
            update(current.revision, False), update(current.revision, True), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(r, SkillConflict) for r in results), 1, results)
        self.assertEqual(sum(not isinstance(r, Exception) for r in results), 1, results)
        winner = next(r for r in results if not isinstance(r, Exception))
        if winner.enabled:
            await update(winner.revision, False)
        self.assertFalse(manifest.exists())
        await refresh()
        self.assertFalse(manifest.exists())

    async def test_concurrent_release_then_restore_and_edit(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(create_test_tables, User, Agent, Skill, SkillAgent, SkillInstallDraft, SkillVersion)
        async with self.sessions() as db:
            db.add(User(uid="alice", email=self.user.email, password_hash="-"))
            service = SkillService(db)
            draft = await service.prepare(self.user, "SKILL.md", b"---\nname: demo\ndescription: Check\n---\noriginal")
            original = await service.install(self.user, draft.id, SkillInstall(agent_slugs=[]), shared=False)

        async def publish():
            async with self.sessions() as db:
                return await SkillService(db).release_version(self.user, "demo", original.revision)

        results = await asyncio.gather(publish(), publish(), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, SkillConflict) for r in results), 1, results)
        version = next(r.version for r in results if not isinstance(r, Exception))
        async with self.sessions() as db:
            edited = await SkillService(db).update(
                self.user, "demo", SkillPatch(expected_revision=original.revision, content=original.content + " change")
            )

        async def change(restore):
            async with self.sessions() as db:
                service = SkillService(db)
                if restore:
                    return await service.restore_version(self.user, "demo", version, edited.revision)
                return await service.update(
                    self.user, "demo", SkillPatch(expected_revision=edited.revision, content=edited.content + " again")
                )

        results = await asyncio.gather(change(True), change(False), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, SkillConflict) for r in results), 1, results)
        winner = next(r for r in results if not isinstance(r, Exception))
        async with self.sessions() as db:
            service = SkillService(db)
            self.assertEqual(await service.detail(self.user, "demo"), winner)
            history = await service.list_versions(self.user, "demo")
            self.assertEqual(history.revision, winner.revision)
            self.assertEqual([v.content_hash for v in history.versions], [original.content_hash])
