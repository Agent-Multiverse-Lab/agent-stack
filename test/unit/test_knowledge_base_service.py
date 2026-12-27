"""知识库生命周期服务测试。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.services.knowledge_service import operations as knowledge_service


class FakeSession:
    """记录事务边界与删除动作。"""

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.deleted = []
        self.added = []

    def add(self, row):
        self.added.append(row)

    async def commit(self) -> None:
        """记录提交。"""
        self.commits += 1

    async def rollback(self) -> None:
        """记录回滚。"""
        self.rollbacks += 1

    async def delete(self, obj) -> None:
        """记录待删除对象。"""
        self.deleted.append(obj)


class FakeKnowledgeBaseRepository:
    """返回固定知识库列表。"""

    def __init__(self, *, bases=None, exists=True) -> None:
        self.bases = bases or []
        self.exists = exists

    async def list_for_user(self, *, uid):
        """返回用户知识库。"""
        return self.bases

    async def get_for_user(self, *, uid, kb_id):
        """返回指定知识库。"""
        if not self.exists:
            return None
        return SimpleNamespace(kb_id=kb_id, name="docs", description="", status="active")


class FakeKnowledgeFileRepository:
    """返回固定文件列表。"""

    async def list_for_user(self, *, uid, kb_id):
        """返回两个测试文件。"""
        return [SimpleNamespace(file_id="f1"), SimpleNamespace(file_id="f2")]


class FakeBindingRepository:
    """返回固定 Embedding 绑定。"""

    def __init__(self, *, binding=None) -> None:
        self.binding = binding

    async def get(self, *, uid, kb_id):
        """返回测试绑定。"""
        return self.binding


class KnowledgeBaseServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_list_returns_user_knowledge_bases(self) -> None:
        """列出当前用户全部知识库。"""
        bases = [SimpleNamespace(kb_id="kb-1"), SimpleNamespace(kb_id="kb-2")]
        with patch.object(
            knowledge_service,
            "KnowledgeBaseRepository",
            return_value=FakeKnowledgeBaseRepository(bases=bases),
        ):
            result = await knowledge_service.list_knowledge_bases(
                FakeSession(),
                uid="user-1",
            )

        self.assertEqual(["kb-1", "kb-2"], [item.kb_id for item in result])

    async def test_get_rejects_unknown_knowledge_base(self) -> None:
        """不存在或不属于当前用户的知识库不可读。"""
        with patch.object(
            knowledge_service,
            "KnowledgeBaseRepository",
            return_value=FakeKnowledgeBaseRepository(exists=False),
        ):
            with self.assertRaisesRegex(LookupError, "知识库不存在"):
                await knowledge_service.get_knowledge_base(
                    FakeSession(),
                    uid="user-1",
                    kb_id="kb-9",
                )

    async def test_delete_records_each_cleanup_in_business_transaction(self) -> None:
        session = FakeSession()
        workspace = AsyncMock()
        binding = SimpleNamespace(collection_name="kb_collection")
        with (
            patch.object(knowledge_service, "KnowledgeWorkspaceRepository", return_value=workspace),
            patch.object(
                knowledge_service, "KnowledgeFileRepository", return_value=FakeKnowledgeFileRepository()
            ),
            patch.object(
                knowledge_service,
                "KnowledgeEmbeddingBindingRepository",
                return_value=FakeBindingRepository(binding=binding),
            ),
        ):
            result = await knowledge_service.delete_knowledge_base(session, uid="user-1", kb_id="kb-1")

        self.assertEqual(2, result["deleted_file_count"])
        self.assertEqual(session.deleted, [workspace.require_base.return_value])
        self.assertCountEqual(
            [(item.kind, item.payload) for item in session.added],
            [
                ("collection", {"collection_name": "kb_collection"}),
                ("collection", {"collection_name": knowledge_service._entity_collection_name("user-1", "kb-1")}),
                ("graph", {"kb_id": "kb-1"}),
                ("prefix", {"prefix": "knowledge-files/user-1/kb-1/"}),
            ],
        )
        self.assertEqual(1, session.commits)
