"""知识库统计只返回固定分类下的聚合值。"""

import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.infrastructure.database.models import KnowledgeBase, KnowledgeChunk, KnowledgeFile, KnowledgeFolder, User
from backend.services.knowledge_service.dashboard import knowledge_stats
from test.support.schema import create_test_tables
from test.support.sqlite import AsyncSessionAdapter

START = datetime(2026, 12, 20, tzinfo=UTC)
END = START + timedelta(days=7)


class DashboardKnowledgeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            create_test_tables(connection, User, KnowledgeBase, KnowledgeFolder, KnowledgeFile, KnowledgeChunk)
        self.session = Session(self.engine)
        self.addCleanup(self.session.close)
        self.db = AsyncSessionAdapter(self.session)

    async def test_empty_inventory(self):
        stats = await knowledge_stats(self.db, START, END)
        self.assertEqual(stats.file_type_distribution, {})
        self.assertEqual(stats.knowledge_bases_by_type, {})
        self.assertEqual((stats.total_files, stats.total_storage_size, stats.total_chunks, stats.new_files), (0, 0, 0, 0))
        self.assertEqual((stats.total_knowledge_bases, stats.new_knowledge_bases), (0, 0))

    async def test_window_redaction_and_current_publication(self):
        self.session.add(User(uid="private", email="private@example.com", password_hash="unused"))
        self.session.flush()
        for key, created_at, settings in (
            ("local", START - timedelta(seconds=1), {}),
            ("remote", START, {"kb_type": "notion"}),
            ("other", END, {"kb_type": "private-connector"}),
        ):
            self.session.add(KnowledgeBase(kb_id=key, uid="private", name=f"private-{key}", settings=settings, created_at=created_at))
        self.session.flush()
        for key, name, created_at, status in (
            ("a", "private.v1.PDF", START, "indexed"),
            ("b", "private.pdf", END, "extracting"),
            ("c", "private.private", START - timedelta(seconds=1), "failed"),
            ("d", "private", END - timedelta(seconds=1), "uploaded"),
        ):
            self.session.add(KnowledgeFile(
                kb_id="local", file_id=key, original_file_name=name, original_object_name=f"private/{key}",
                file_size=10, content_type="private", created_at=created_at, status=status, index_generation="current",
            ))
        self.session.flush()
        for key, index, generation in (("a", 0, "current"), ("a", 1, "current"), ("a", 2, "stale"), ("b", 0, "current"), ("c", 0, "current")):
            self.session.add(KnowledgeChunk(
                chunk_id=f"{key}{index}", file_id=key, kb_id="local", generation=generation,
                chunk_index=index, content="private", location={},
            ))
        self.session.commit()
        statements = []
        event.listen(self.engine, "before_cursor_execute", lambda conn, cursor, sql, *args: statements.append(sql))
        stats = await knowledge_stats(self.db, START, END)
        self.assertEqual(len(statements), 3)
        self.assertNotIn("knowledge_chunk.content", " ".join(statements))
        self.assertNotIn("private", stats.model_dump_json())
        self.assertEqual(stats.model_dump(), {
            "total_knowledge_bases": 3, "new_knowledge_bases": 1,
            "total_files": 4, "new_files": 2, "total_storage_size": 40, "total_chunks": 3,
            "file_type_distribution": {"PDF": 2, "Other": 2},
            "knowledge_bases_by_type": {"Milvus": 1, "Notion": 1, "Other": 1},
        })
