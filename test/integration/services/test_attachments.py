"""用真实 MinIO、SQLite 和工作区验证附件写入、回滚和下载。"""

import os
from io import BytesIO
from unittest import skipUnless
from uuid import UUID

import httpx
from PIL import Image
from sqlalchemy.exc import IntegrityError

from backend.infrastructure.database.models import Attachment, Message
from backend.infrastructure.storage.minio import ATTACHMENT_BUCKET_NAME
from backend.services.agent_service import attachments as attachment_service
from backend.services.agent_service import projects as project_service
from backend.services.agent_service.repositories import MessageAttachmentRepository
from backend.services.workspace_service.paths import ensure_workspace
from backend.shared.image_process import store_image_assets
from test.support.chat_files import ChatFileCase
from test.support.object_storage import isolated_storage


@skipUnless(os.getenv("RUN_DOCKER_SANDBOX_TEST") == "1" or os.getenv("SANDBOX_TEST_MINIO_PORT"), "需要隔离的 MinIO")
class AttachmentStorageTest(ChatFileCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = cls.enterClassContext(isolated_storage())

    async def upload(self):
        response = await self.client.post("/files", files={"files": ("data.txt", b"note", "text/plain")})
        self.assertEqual(response.status_code, 201, response.text)
        result, = response.json()
        item = self.session.query(Attachment).one()
        self.assertEqual(UUID(item.file_id).version, 4)
        self.assertEqual(item.file_id, result["file_id"])
        self.assertEqual(item.object_name, f"save/attachments/{item.file_id}")
        return item

    async def test_download_and_save_follow_the_moved_object_and_enforce_size(self):
        item = await self.upload()
        params = {"user_id": 1, "thread_id": "thread", "file_ids": [item.file_id]}
        rows, copied = await attachment_service.prepare_message_attachments(self.db, **params)
        self.assertEqual(rows, [item])
        self.session.commit()
        await attachment_service.delete_copied_sources(copied)
        self.assertEqual(item.object_name, f"save/thread/attachments/{item.file_id}")
        self.assertEqual(await attachment_service.prepare_message_attachments(self.db, **params), ([item], []))

        path = f"/files/{item.file_id}/download"
        response = await self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"note")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["content-type"], "application/octet-stream")
        self.assertIn("attachment;", response.headers["content-disposition"])
        root = ensure_workspace("user-1", "thread")
        saved = await self.client.post("/sandbox/workspace/save-as", json={**self.target, "file_id": item.file_id})
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(saved.json(), {"path": "/workspace/copy.md"})
        self.assertEqual((root / "copy.md").read_bytes(), b"note")
        for size in (attachment_service.MAX_DOCUMENT_SIZE + 1, 3, 5):
            item.file_size = size
            self.assertEqual((await self.client.get(path)).status_code, 422)
        item.file_size = 4
        self.assertEqual((await self.client.get(path)).content, b"note")

    async def test_failed_upload_and_move_remove_only_uncommitted_objects(self):
        def objects():
            return {item.object_name for item in self.storage.get_client().list_objects(ATTACHMENT_BUCKET_NAME, recursive=True)}

        self.storage.check_buckets_status(ATTACHMENT_BUCKET_NAME)
        before = objects()
        upload = attachment_service.AttachmentUpload(file_name="data.txt", content_type="text/plain", content=b"note")
        with self.assertRaises(IntegrityError):
            await attachment_service.upload_attachments(self.db, user_id=-1, uploads=[upload])
        self.assertEqual(objects(), before)
        self.assertEqual(self.session.query(Attachment).count(), 0)
        item = await self.upload()
        original = item.object_name
        self.session.connection().exec_driver_sql(
            "CREATE TRIGGER reject_move BEFORE UPDATE OF object_name ON attachment "
            "BEGIN SELECT RAISE(ABORT, 'move denied'); END"
        )
        with self.assertRaisesRegex(IntegrityError, "move denied"):
            await attachment_service.prepare_message_attachments(
                self.db, user_id=1, file_ids=[item.file_id], thread_id="thread",
            )
        self.session.rollback()
        self.assertEqual(objects(), before | {original})
        self.assertEqual(item.object_name, original)

    async def test_project_retry_preserves_user_edits_and_rechecks_ownership(self):
        item = await self.upload()
        (self.root / "workspaces/user-1/test").mkdir(parents=True)
        project = await project_service.create_project(self.db, uid="user-1", name="Test", workdir_path="test")
        message = Message(agent_session_id=1, role="user", content="附件")
        self.session.add(message)
        self.session.flush()
        await MessageAttachmentRepository(self.db).create_links(message_id=message.id, attachments=[item])
        workdir = project["workdir_path"]

        async def copy():
            return await attachment_service.materialize_attachments(
                self.db, uid="user-1", user_id=1, message_id=message.id, workdir=workdir, file_ids=[item.file_id],
            )

        for _ in range(2):
            self.assertEqual(await copy(), [f"/workspace/uploads/{item.file_id}/data.txt"])
        local = self.root / "workspaces/user-1" / workdir / "uploads" / item.file_id / "data.txt"
        local.write_bytes(b"edit")
        with self.assertRaisesRegex(ValueError, "已修改"):
            await copy()
        self.assertEqual(local.read_bytes(), b"edit")
        item.user_id = 2
        with self.assertRaisesRegex(ValueError, "不可用"):
            await copy()

    async def test_original_and_thumbnail_are_readable_through_signed_urls(self):
        data = BytesIO()
        Image.new("RGB", (512, 256), "blue").save(data, format="PNG")
        image = await store_image_assets(
            agent_session_id=42, filename="chart.png", content=data.getvalue(), content_type="image/png",
        )
        self.assertTrue(image.file_key.startswith("agent_sessions/42/images/"))
        self.assertEqual(image.thumb_file_key, image.file_key.removesuffix(".png") + "_thumb.png")
        async with httpx.AsyncClient(trust_env=False) as client:
            self.assertEqual((await client.get(image.access_url)).content, data.getvalue())
            thumbnail = await client.get(image.thumb_url)
            with Image.open(BytesIO(thumbnail.content)) as result:
                self.assertEqual(result.size, (256, 128))
