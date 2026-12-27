"""知识文件解析阶段契约测试。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from backend.services.knowledge_service import operations as knowledge_service
from backend.services.knowledge_service.flow import ParsedDocument


class FakeSession:
    """记录事务边界。"""

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        """记录提交。"""
        self.commits += 1

    async def rollback(self) -> None:
        """记录回滚。"""
        self.rollbacks += 1


class FakeKnowledgeBaseRepository:
    """返回固定知识库。"""

    def __init__(self, *, exists=True) -> None:
        self.exists = exists

    async def get_for_user(self, **kwargs):
        """返回用户拥有的知识库。"""
        if not self.exists:
            return None
        return SimpleNamespace(kb_id=kwargs["kb_id"])


class FakeKnowledgeFileRepository:
    """在内存中维护知识文件状态。"""

    def __init__(self, knowledge_file=None, *, files=None) -> None:
        self.knowledge_file = knowledge_file
        self.files = files or []

    async def create(self, **values):
        """创建上传文件记录。"""
        self.knowledge_file = SimpleNamespace(
            **values,
            markdown_object_name=None,
            status="uploaded",
            error_message=None,
        )
        return self.knowledge_file

    async def get_for_user(self, **kwargs):
        """返回当前文件。"""
        return self.knowledge_file

    async def list_for_user(self, **kwargs):
        """返回当前知识库中的文件。"""
        return self.files


class FakeStorage:
    """记录 RustFS 下载和上传。"""

    def __init__(self) -> None:
        self.uploads = []

    async def aupload_file(
        self,
        bucket_name,
        object_name,
        content_data,
        content_type=None,
    ):
        """记录上传内容。"""
        self.uploads.append((bucket_name, object_name, content_data, content_type))

    async def adownload_file(self, bucket_name, object_name):
        """返回固定原文件。"""
        return b"source"

    async def adelete_file(self, bucket_name, object_name):
        """模拟删除原文件。"""
        return True


class FakePipeline:
    """只执行解析，不暴露分块入口。"""

    async def parse_document(self, content, *, file_name):
        """返回固定 Markdown。"""
        return ParsedDocument(
            name=file_name,
            suffix=".txt",
            markdown="# Parsed\n\ncontent",
        )


class KnowledgeParseServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.storage = FakeStorage()
        self.knowledge_bases = FakeKnowledgeBaseRepository()
        self.knowledge_files = FakeKnowledgeFileRepository()
        self.storage_patch = patch(
            "backend.services.knowledge_service.operations.get_storage",
            return_value=self.storage,
        )
        self.pipeline_patch = patch(
            "backend.services.knowledge_service.operations.Pipeline",
            return_value=FakePipeline(),
        )
        self.knowledge_base_repository_patch = patch(
            "backend.services.knowledge_service.operations.KnowledgeBaseRepository",
            return_value=self.knowledge_bases,
        )
        self.knowledge_file_repository_patch = patch(
            "backend.services.knowledge_service.operations.KnowledgeFileRepository",
            return_value=self.knowledge_files,
        )
        self.storage_patch.start()
        self.pipeline_patch.start()
        self.knowledge_base_repository_patch.start()
        self.knowledge_file_repository_patch.start()
        self.addCleanup(self.storage_patch.stop)
        self.addCleanup(self.pipeline_patch.stop)
        self.addCleanup(self.knowledge_base_repository_patch.stop)
        self.addCleanup(self.knowledge_file_repository_patch.stop)

    async def test_list_files_for_current_knowledge_base(self) -> None:
        """只返回当前用户指定知识库中的文件。"""
        self.knowledge_files.files = [
            SimpleNamespace(file_id="file-1"),
            SimpleNamespace(file_id="file-2"),
        ]

        result = await knowledge_service.list_files(
            FakeSession(),
            uid="user-1",
            kb_id="kb-1",
        )

        self.assertEqual(["file-1", "file-2"], [item.file_id for item in result])

    async def test_list_files_rejects_unknown_knowledge_base(self) -> None:
        """不存在或不属于当前用户的知识库不能读取文件列表。"""
        self.knowledge_bases.exists = False

        with self.assertRaisesRegex(LookupError, "知识库不存在"):
            await knowledge_service.list_files(
                FakeSession(),
                uid="user-1",
                kb_id="kb-1",
            )

    async def test_upload_creates_knowledge_file_without_parsing(self) -> None:
        session = FakeSession()

        knowledge_file = await knowledge_service.upload_file(
            session,
            uid="user-1",
            kb_id="kb-1",
            file_name="guide.txt",
            content=b"content",
            content_type="text/plain",
        )

        self.assertEqual("uploaded", knowledge_file.status)
        self.assertIsNone(knowledge_file.markdown_object_name)
        self.assertIn("/original/guide.txt", knowledge_file.original_object_name)
        self.assertEqual(1, session.commits)

    async def test_parse_file_saves_markdown_without_chunking(self) -> None:
        session = FakeSession()
        knowledge_file = SimpleNamespace(
            file_id="file-1",
            kb_id="kb-1",
            original_file_name="guide.txt",
            original_object_name="original/guide.txt",
            markdown_object_name=None,
            content_type="text/plain",
            file_size=6,
            status="uploaded",
            error_message=None,
        )
        self.knowledge_files.knowledge_file = knowledge_file

        knowledge_file.markdown_revision = 0
        knowledge_file.index_generation = None
        task = SimpleNamespace(payload={}, results=[])
        lease = AsyncMock(token="owner")
        lease.file.return_value = (task, knowledge_file)
        session.add = Mock()
        session.delete = AsyncMock()
        result = await knowledge_service.parse_file(
            session,
            lease=lease,
            uid="user-1",
            kb_id="kb-1",
            file_id="file-1",
        )

        self.assertEqual("parsed", result.status)
        self.assertTrue(result.markdown_object_name.endswith(".md"))
        self.assertEqual(result.markdown_object_name, self.storage.uploads[0][1])
        self.assertEqual(task.results, [{"file_id": "file-1", "revision": 1, "success": True}])
        self.assertEqual(
            b"# Parsed\n\ncontent",
            self.storage.uploads[0][2],
        )
        self.assertEqual(2, session.commits)
