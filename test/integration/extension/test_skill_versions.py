"""通过技能 API 验证历史包的访问边界、比较和原子恢复。"""

import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from backend.api.dependencies.auth import get_current_user
from backend.api.router.extensions.skills import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, Skill, SkillAgent, SkillVersion, User
from backend.services.extension_service.skills.package import SkillPackage
from backend.services.extension_service.skills.versions import MAX_VERSIONS
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

DOC = "---\nname: review\ndescription: Inspect columns\nversion: '1.0'\n---\nRead the table.\n"
ASSETS = {"assets/data.bin": "/wEC", "docs/old.txt": "b2xkCg==", "empty.txt": ""}
BASE = "review/versions"


class SkillDatabase(AsyncSessionAdapter):
    async def delete(self, row):
        self.session.delete(row)

    async def refresh(self, row, fields=None):
        self.session.refresh(row, fields)


class SkillVersionsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(config, "save_dir", self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(config, "admin_emails", "admin@example.test"))
        # 分开请求使用独立连接，提交失败后不能复用仍处于失败事务的 SQLite 连接。
        self.engine = create_engine(f"sqlite:///{config.save_dir}/skills.db", poolclass=NullPool)
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        with self.engine.begin() as conn:
            create_test_tables(conn, User, Agent, Skill, SkillAgent, SkillVersion)
        self.owner, self.reader, self.admin = [
            User(uid=name, email=f"{name}@example.test", password_hash="-") for name in ("owner", "reader", "admin")
        ]
        self.user = self.owner
        with Session(self.engine, expire_on_commit=False) as db:
            db.add_all([self.owner, self.reader, self.admin])
            db.add_all([Agent(slug=name, name=name, backend_id=name) for name in ("leader", "child")])
            db.commit()

        async def database():
            with Session(self.engine, expire_on_commit=False) as db:
                yield SkillDatabase(db)
                db.commit()

        self.app = FastAPI()
        self.app.include_router(router, prefix="/api")
        self.app.dependency_overrides[get_db] = database
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.http = await self.enterAsyncContext(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test/api/skills/")
        )

    def install(self, slug="review", *, shared=False, builtin=False):
        package = SkillPackage.parse(DOC.replace("review", slug), ASSETS)
        with Session(self.engine, expire_on_commit=False) as db:
            row = Skill(
                slug=slug, name=slug, uid=self.user.uid, description=package.description,
                instruction=package.content, skill_assets=package.assets, version=package.version,
                content_hash=package.content_hash, source_type="builtin" if builtin else "upload",
                visibility="shared" if shared else "private", share_config={"allowed_uids": ["reader"]} if shared else {},
                agents=[db.scalar(select(Agent).where(Agent.slug == "leader"))],
            )
            db.add(row)
            db.commit()
            return {"expected_revision": row.revision}

    async def release(self, token):
        response = await self.http.post(BASE, json=token)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(set(response.json()), {"version", "content_hash", "created_at"})
        return response.json()

    async def test_compare_restore_full_package_preserves_current_access_and_bindings(self):
        self.user = self.admin
        initial = self.install(shared=True)
        before = (await self.http.get("review/content")).json()
        first = await self.release(initial)
        self.assertEqual(first["content_hash"], before["content_hash"])
        self.assertEqual((await self.http.post(BASE, json=initial)).status_code, 409)
        self.assertEqual((await self.http.get("review/content")).json(), before)

        edit = await self.http.patch("review", json={
            **initial, "enabled": False, "agent_slugs": ["child"], "allowed_uids": ["owner"],
            "content": DOC.replace("1.0", "2.0").replace("Inspect columns", "Inspect rows"),
            "files": {"docs/old.txt": None, "docs/new.txt": "new\n", "assets/data.bin": "text"},
        })
        self.assertEqual(edit.status_code, 200, edit.text)
        token = {"expected_revision": edit.json()["revision"]}
        second = await self.release(token)
        history = await self.http.get(BASE)
        self.assertEqual(history.headers["Cache-Control"], "no-store")
        self.assertEqual(history.json(), {"revision": edit.json()["revision"], "versions": [second, first]})
        url = f"{BASE}/{first['version']}"
        comparison = await self.http.get(f"{url}/compare", params=token)
        self.assertEqual(comparison.headers["Cache-Control"], "no-store")
        changes = comparison.json()
        files = {f["path"]: f for f in changes["files"]}
        self.assertEqual({path: f["status"] for path, f in files.items()}, {
            "SKILL.md": "modified", "docs/old.txt": "removed", "docs/new.txt": "added", "assets/data.bin": "modified",
        })
        self.assertTrue(files["assets/data.bin"]["binary"])
        self.assertIsNone(files["assets/data.bin"]["diff"])
        self.assertIn("-description: Inspect columns", files["SKILL.md"]["diff"])
        self.assertIn("+description: Inspect rows", files["SKILL.md"]["diff"])
        self.assertFalse(files["SKILL.md"]["truncated"])

        restored = await self.http.post(f"{url}/restore", json=token)
        self.assertEqual(restored.status_code, 200, restored.text)
        current = restored.json()
        self.assertNotEqual(current["revision"], edit.json()["revision"])
        for field in ("agent_slugs", "enabled", "allowed_uids", "visibility"):
            self.assertEqual(current[field], edit.json()[field])
        for field in ("content", "description", "version", "files", "content_hash"):
            self.assertEqual(current[field], before[field])
        data = (await self.http.get("review/export")).content
        self.assertEqual(SkillPackage.upload("out.zip", data), SkillPackage.parse(DOC, ASSETS))
        token = {"expected_revision": current["revision"]}
        self.assertEqual((await self.http.get(f"{url}/compare", params=token)).json(), {"files": []})
        between = await self.http.get(f"{url}/compare", params={**token, "target": second["version"]})
        self.assertEqual(between.json(), changes)
        self.assertEqual((await self.http.delete(url, params=token)).status_code, 204)
        self.assertEqual((await self.http.get("review/content")).json(), current)
        self.assertEqual((await self.http.post(f"{url}/restore", json=token)).status_code, 404)
        self.assertEqual((await self.http.get(BASE)).json()["versions"], [second])

    async def assert_rejected(self, token, version, status, base=BASE, *, include_list=True):
        url = f"{base}/{version}"
        if include_list:
            self.assertEqual((await self.http.get(base)).status_code, status)
        self.assertEqual((await self.http.post(base, json=token)).status_code, status)
        self.assertEqual((await self.http.get(f"{url}/compare", params=token)).status_code, status)
        self.assertEqual((await self.http.post(f"{url}/restore", json=token)).status_code, status)
        self.assertEqual((await self.http.delete(url, params=token)).status_code, status)

    async def test_private_builtin_and_anonymous_access(self):
        token = self.install()
        version = (await self.release(token))["version"]
        builtin = self.install("builtin", builtin=True)
        await self.assert_rejected(builtin, version, 403, "builtin/versions")
        for self.user in (self.reader, self.admin):
            await self.assert_rejected(token, version, 404)
        del self.app.dependency_overrides[get_current_user]
        await self.assert_rejected(token, version, 401)

    async def test_shared_readers_cannot_discover_history(self):
        self.user = self.admin
        token = self.install(shared=True)
        version = (await self.release(token))["version"]
        self.user = self.reader
        self.assertEqual((await self.http.get("review/content")).status_code, 200)
        await self.assert_rejected(token, version, 403)
        self.user = self.owner
        await self.assert_rejected(token, version, 404)

    async def test_revision_required_and_snapshot_cannot_override_access(self):
        token = self.install()
        version = (await self.release(token))["version"]
        await self.assert_rejected({}, version, 422, include_list=False)
        url = f"{BASE}/{version}/restore"
        for path in (BASE, url):
            response = await self.http.post(path, json={**token, "enabled": False, "allowed_uids": ["reader"]})
            self.assertEqual(response.status_code, 422)
        current = (await self.http.get("review/content")).json()
        self.assertEqual(current["revision"], token["expected_revision"])
        self.assertTrue(current["enabled"])
        self.assertIsNone(current["allowed_uids"])

    async def test_stale_revision_cross_skill_and_reinstall(self):
        token = self.install()
        version = (await self.release(token))["version"]
        other = self.install("other")
        url = f"other/versions/{version}"
        self.assertEqual((await self.http.get(f"{url}/compare", params=other)).status_code, 404)
        self.assertEqual((await self.http.post(f"{url}/restore", json=other)).status_code, 404)
        self.assertEqual((await self.http.delete(url, params=other)).status_code, 404)
        second = (await self.http.post("other/versions", json=other)).json()
        between = await self.http.get(f"{BASE}/{version}/compare", params={**token, "target": second["version"]})
        self.assertEqual(between.status_code, 404)
        current = (await self.http.post(f"{BASE}/{version}/restore", json=token)).json()
        self.assertNotEqual(current["revision"], token["expected_revision"])
        await self.assert_rejected(token, version, 409, include_list=False)
        self.assertEqual((await self.http.get("review/content")).json(), current)
        self.assertEqual(len((await self.http.get(BASE)).json()["versions"]), 1)
        self.assertEqual((await self.http.delete("review", params={"expected_revision": current["revision"]})).status_code, 204)
        with Session(self.engine) as db:
            self.assertEqual(db.scalars(select(SkillVersion.version)).all(), [second["version"]])
        self.user = self.reader
        self.install()
        self.assertEqual((await self.http.get(BASE)).json()["versions"], [])

    async def test_corruption_never_changes_current_package(self):
        token = self.install()
        version = (await self.release(token))["version"]
        url = f"{BASE}/{version}"
        saved = (await self.http.patch("review", json={**token, "content": DOC + "New body."})).json()
        token = {"expected_revision": saved["revision"]}
        other = SkillPackage.parse(DOC.replace("review", "other"), ASSETS)
        original_hash = SkillPackage.parse(DOC, ASSETS).content_hash
        for content, assets, digest in (
            (DOC + "tampered", ASSETS, original_hash),
            (DOC, {"../outside": "YQ=="}, original_hash),
            (DOC, {"doc": "invalid base64"}, original_hash),
            (other.content, other.assets, other.content_hash),
        ):
            with Session(self.engine) as db:
                row = db.scalar(select(SkillVersion))
                row.instruction, row.skill_assets, row.content_hash = content, assets, digest
                db.commit()
            self.assertEqual((await self.http.post(f"{url}/restore", json=token)).status_code, 422)
            self.assertEqual((await self.http.get(f"{url}/compare", params=token)).status_code, 422)
            self.assertEqual((await self.http.get("review/content")).json(), saved)

    async def test_limit_keeps_older_versions_until_explicit_deletion(self):
        token = self.install()
        with Session(self.engine) as db:
            skill_id = db.scalar(select(Skill.id))
            for i in range(MAX_VERSIONS):
                package = SkillPackage.parse(DOC + str(i), {})
                db.add(SkillVersion(
                    skill_id=skill_id, version=f"20261227-{i:08x}", content_hash=package.content_hash,
                    instruction=package.content, skill_assets=package.assets,
                ))
            db.commit()
        initial = (await self.http.get(BASE)).json()
        self.assertEqual(len(initial["versions"]), MAX_VERSIONS)
        self.assertEqual((await self.http.post(BASE, json=token)).status_code, 422)
        self.assertEqual((await self.http.get(BASE)).json(), initial)
        oldest = initial["versions"][-1]["version"]
        self.assertEqual((await self.http.delete(f"{BASE}/{oldest}", params=token)).status_code, 204)
        await self.release(token)
        self.assertEqual(len((await self.http.get(BASE)).json()["versions"]), MAX_VERSIONS)

    async def test_failed_commit_rolls_back_release_restore_and_delete(self):
        token = self.install()
        first = await self.release(token)
        url = f"{BASE}/{first['version']}"
        saved = (await self.http.patch("review", json={**token, "content": DOC + "New body."})).json()
        token = {"expected_revision": saved["revision"]}
        history = (await self.http.get(BASE)).json()

        async def failing_database():
            with Session(self.engine, expire_on_commit=False) as db:
                # 使用延迟外键，让写入和 flush 成功，仅在提交时失败。
                db.connection().exec_driver_sql("PRAGMA defer_foreign_keys=ON")
                db.add(SkillAgent(skill_id=-1, agent_id=-1))
                yield SkillDatabase(db)
                db.commit()

        for method, path, payload in (
            ("POST", BASE, {"json": token}),
            ("POST", f"{url}/restore", {"json": token}),
            ("DELETE", url, {"params": token}),
        ):
            with patch.dict(self.app.dependency_overrides, {get_db: failing_database}), self.assertRaises(IntegrityError):
                await self.http.request(method, path, **payload)
            self.assertEqual((await self.http.get("review/content")).json(), saved)
            self.assertEqual((await self.http.get(BASE)).json(), history)
