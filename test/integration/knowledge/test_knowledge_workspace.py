"""工作区的目录归属、模型绑定和逐文件任务结果。"""

import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import (
    Department,
    KnowledgeBase,
    KnowledgeCleanup,
    KnowledgeEmbeddingBinding,
    KnowledgeFile,
    KnowledgeFolder,
    KnowledgeIdentity,
    KnowledgeTask,
    User,
)
from backend.services.knowledge_service import operations
from backend.services.knowledge_service import tasks as task_service
from backend.services.knowledge_service import workspace as service
from backend.services.knowledge_service.repositories.task_repository import TaskLease, claim_next
from backend.services.knowledge_service.schemas import KnowledgeBaseUpdate, KnowledgeFileUpdate, KnowledgeFolderCreate
from test.support.sqlite import AsyncSessionAdapter


class KnowledgeWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        tables = [model.__table__ for model in (User, Department, KnowledgeIdentity, KnowledgeBase, KnowledgeFolder, KnowledgeFile, KnowledgeEmbeddingBinding, KnowledgeTask, KnowledgeCleanup)]
        KnowledgeBase.metadata.create_all(self.engine, tables=tables)
        self.session = Session(self.engine, expire_on_commit=False)
        self.db = AsyncSessionAdapter(self.session)
        self.session.add_all([User(uid='u1', email='u1@test', password_hash='x'), User(uid='u2', email='u2@test', password_hash='x')])
        self.session.add_all([KnowledgeBase(kb_id='kb1', uid='u1', name='Docs', description='', settings={}), KnowledgeBase(kb_id='kb2', uid='u2', name='Other', description='', settings={})])
        self.session.add_all([
            KnowledgeFile(file_id='f1', kb_id='kb1', original_file_name='one.txt', original_object_name='original/one', content_type='text/plain', file_size=1),
            KnowledgeFile(file_id='f2', kb_id='kb1', original_file_name='two.txt', original_object_name='original/two', content_type='text/plain', file_size=1),
            KnowledgeFile(file_id='foreign', kb_id='kb2', original_file_name='private.txt', original_object_name='original/private', content_type='text/plain', file_size=1),
        ])
        self.session.add(KnowledgeEmbeddingBinding(
            uid="u1", kb_id="kb1", collection_name="collection", embedding_model_spec="provider/bound",
            embedding_dimension=3, embedding_batch_size=1,
        ))
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    async def test_owner_and_folder_cycle(self):
        for kb_id in ("kb2", "missing"):
            with self.subTest(kb_id=kb_id), self.assertRaisesRegex(LookupError, "知识库不存在"):
                await operations.get_graph(self.db, uid="u1", kb_id=kb_id)
        with self.assertRaises(LookupError):
            await service.list_folders(self.db, 'u2', 'kb1')
        root = await service.save_folder(self.db, 'u1', 'kb1', KnowledgeFolderCreate(name='A'))
        child = await service.save_folder(self.db, 'u1', 'kb1', KnowledgeFolderCreate(name='B', parent_id=root['folder_id']))
        with self.assertRaisesRegex(ValueError, '子目录'):
            await service.save_folder(self.db, 'u1', 'kb1', KnowledgeFolderCreate(name='A', parent_id=child['folder_id']), root['folder_id'])

    async def test_move_keeps_object_identity_and_rejects_foreign_folder(self):
        folder = await service.save_folder(self.db, 'u1', 'kb1', KnowledgeFolderCreate(name='Manuals'))
        await service.update_file(self.db, 'u1', 'kb1', 'f1', KnowledgeFileUpdate(name='renamed.txt', folder_id=folder['folder_id']))
        row = self.session.get(KnowledgeFile, 'f1')
        self.assertEqual(row.original_object_name, 'original/one')
        self.assertEqual(row.original_file_name, 'renamed.txt')
        with self.assertRaisesRegex(ValueError, '内容'):
            await service.delete_folder(self.db, 'u1', 'kb1', folder['folder_id'])
        foreign = await service.save_folder(self.db, 'u2', 'kb2', KnowledgeFolderCreate(name='Private'))
        with self.assertRaises(LookupError):
            await service.update_file(self.db, 'u1', 'kb1', 'f1', KnowledgeFileUpdate(name='x', folder_id=foreign['folder_id']))

    async def test_chat_without_matching_files_needs_no_model(self):
        # private.txt 只存在于另一用户的知识库。空结果必须在加载模型前返回。
        self.session.get(KnowledgeBase, "kb1").settings = {"file_name": "private.txt"}
        self.session.commit()
        result = await operations.chat(
            self.db, uid="u1", kb_id="kb1", query="文档内容是什么？", limit=8, model_ref="missing:chat",
        )
        self.assertEqual(result, {"kb_id": "kb1", "answer": "知识库中未找到与问题相关的内容。", "citations": []})

    async def test_bound_model_cannot_be_replaced(self):
        payload = KnowledgeBaseUpdate(name='Docs', settings={'embedding_model_spec': 'provider/other'})
        with self.assertRaisesRegex(ValueError, '不能更换'):
            await service.update_settings(self.db, 'u1', 'kb1', payload)

    async def test_batch_rejects_invalid_files(self):
        for files, error in [(["foreign"], LookupError), (["f1", "f1"], ValueError)]:
            with self.subTest(files=files), self.assertRaises(error):
                await task_service.create_task(self.db, "u1", "kb1", "parse", {"file_ids": files})

        # 任务入队后索引失效，执行时仍须复核文件状态。
        file = self.session.get(KnowledgeFile, "f1")
        file.status = "indexed"
        await task_service.create_task(self.db, "u1", "kb1", "extract", {"file_ids": ["f1"]})
        task = await claim_next(self.db)
        file.status = "parsed"
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "不允许抽取"):
            await operations.extract_file(
                self.db, uid="u1", kb_id="kb1", file_id="f1", lease=TaskLease(task.task_id, task.lease_token),
            )
        self.session.rollback()
        self.assertEqual((file.status, file.processing_task_id), ("parsed", None))

    async def test_cancel_pending_task(self):
        task = await task_service.create_task(self.db, 'u1', 'kb1', 'parse', {'file_ids': ['f1']})
        cancelled = await task_service.cancel_task(self.db, 'u1', task['task_id'], kb_id='kb1')
        self.assertEqual(cancelled['status'], 'cancelled')
