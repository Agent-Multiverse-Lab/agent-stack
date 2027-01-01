"""附件管理与聊天文件另存的 HTTP 契约和文件隔离。"""

import os
from unittest import skipUnless
from urllib.parse import urlsplit
from uuid import uuid4

from backend.infrastructure.database.models import Attachment
from backend.services.agent_service import attachments as attachment_service
from backend.services.workspace_service.paths import ensure_workspace
from test.support.chat_files import ChatFileCase


@skipUnless(os.name == "posix", "Workspace requires POSIX directory descriptors")
class ChatFileTests(ChatFileCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.use_offline_signing()
        self.root = ensure_workspace("user-1", "thread")
        self.source = self.root / "outputs" / "report.md"
        self.source.write_text("original")

    def add_file(self, name="需求.PDF", owner=1):
        key = str(uuid4())
        row = Attachment(file_id=key, user_id=owner, file_name=name, file_size=4, content_type="application/pdf",
                         object_name=f"save/attachments/{key}")
        self.session.add(row)
        self.session.flush()
        return row

    async def test_library_pages_only_owned_matching_files_and_rename_preserves_key(self):
        older, recent = self.add_file(), self.add_file()
        self.add_file("other.pdf")
        self.add_file(owner=2)
        path = f"/files/{recent.file_id}"
        params = {"q": " 需求 ", "limit": 1}
        page = (await self.client.get("/files", params=params)).json()
        self.assertEqual(page["next_before_id"], recent.id)
        item, = page["items"]
        self.assertEqual((item["file_id"], item["suffix"]), (recent.file_id, ".pdf"))
        self.assertNotIn("thread_id", item)
        self.assertNotIn("object_name", item)
        self.assertEqual(urlsplit(item["access_url"]).path, f"/attachment/{recent.object_name}")
        next_page = (await self.client.get("/files", params={**params, "before_id": recent.id})).json()
        self.assertEqual([item["file_id"] for item in next_page["items"]], [older.file_id])
        self.assertIsNone(next_page["next_before_id"])
        for invalid in ("folder/new.pdf", "new.docx"):
            self.assertEqual((await self.client.patch(path, json={"file_name": invalid})).status_code, 422)
        renamed = await self.client.patch(path, json={"file_name": "新需求.pdf"})
        self.assertEqual(renamed.json()["file_name"], "新需求.pdf")
        self.session.expire_all()
        self.assertEqual((recent.file_name, recent.object_name), ("新需求.pdf", f"save/attachments/{recent.file_id}"))

    async def test_deleted_and_foreign_files_are_hidden_from_reads_and_copies(self):
        row, foreign = self.add_file(), self.add_file(owner=2)
        save = "/sandbox/workspace/save-as"
        other = {**self.target, "thread_id": "unowned", "file_id": row.file_id}
        self.assertEqual((await self.client.post(save, json=other)).status_code, 404)
        self.assertEqual((await self.client.delete(f"/files/{row.file_id}")).status_code, 204)
        self.session.expire_all()
        self.assertIsNotNone(row.deleted_at)
        self.assertEqual(row.deleted_at, row.updated_at)
        self.assertEqual((await self.client.get("/files")).json()["items"], [])
        for key in (row.file_id, foreign.file_id, str(uuid4())):
            for suffix in ("", "/download"):
                self.assertEqual((await self.client.get(f"/files/{key}{suffix}")).status_code, 404)
            self.assertEqual((await self.client.post(save, json={**self.target, "file_id": key})).status_code, 404)
            with self.assertRaisesRegex(LookupError, "不属于当前用户"):
                await attachment_service.prepare_message_attachments(
                    self.db, user_id=1, thread_id="thread", file_ids=[key],
                )
        self.assertFalse((self.root / "copy.md").exists())

    async def test_save_copy_never_replaces_existing_file(self):
        body = {**self.target, "path": "/workspace/outputs/report.md"}
        self.assertEqual((await self.client.post("/sandbox/workspace/save-as", json=body)).status_code, 201)
        self.source.write_text("changed")
        self.assertEqual((await self.client.post("/sandbox/workspace/save-as", json=body)).status_code, 409)
        self.assertEqual((self.root / "copy.md").read_text(), "original")
        self.assertEqual(self.source.read_text(), "changed")

    async def test_reject_ambiguous_sources_traversal_and_links(self):
        (self.root / "link").symlink_to(self.source)
        (self.root / "alias").symlink_to(self.source.parent, target_is_directory=True)
        source = {"path": "/workspace/outputs/report.md"}
        for invalid in (
            {}, {**source, "file_id": str(uuid4())}, {**source, "uid": "bob"},
            {"path": "/workspace/link"}, {"path": "/workspace/../private"},
            {**source, "destination": "/workspace/alias"}, {**source, "name": "../file"},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual((await self.client.post("/sandbox/workspace/save-as", json={**self.target, **invalid})).status_code, 422)
