"""用 SQLite 验证会话元数据、历史、排队和归档。"""

from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import uuid4

from backend.configs import config
from backend.infrastructure.database.models import (
    AgentInput,
    AgentRun,
    AgentSession,
    AgentSessionRelation,
    Attachment,
    Message,
    Project,
)
from backend.services.agent_service.repositories import MessageAttachmentRepository
from backend.services.agent_service.sessions import management as session_service
from test.support.sqlite import SQLiteChatTestCase


class ThreadFunctionTest(SQLiteChatTestCase):
    async def create(self, metadata=None, config_snapshot=None):
        return await session_service.create_thread(
            self.db, uid="user-1", agent_id="leader", title="  新会话  ", metadata=metadata, config_snapshot=config_snapshot,
        )

    async def detail(self, thread):
        return await session_service.get_thread_detail(
            self.db, uid=thread.uid, thread_id=thread.thread_id, message_limit=2,
        )

    def run_row(self, thread, status, **values):
        run = AgentRun(
            id=str(uuid4()), uid=thread.uid, agent_session_id=thread.id, thread_id=thread.thread_id,
            agent_id=thread.agent_id, agent_status=status, **values,
        )
        self.session.add(run)
        self.session.flush()
        return run

    def enqueue(self, thread, policy, seq):
        request = AgentInput(
            request_id=str(uuid4()), uid=thread.uid, thread_id=thread.thread_id, agent_id=thread.agent_id,
            content=f"question {seq}", dispatch_policy=policy, queue_seq=seq, status="queued",
            agent_request_config={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}},
        )
        self.session.add(request)
        self.session.flush()
        return request

    async def test_default_snapshot_is_separate_from_metadata_and_public_fields_are_limited(self):
        unbound = await self.create()
        self.assertIsNone(unbound.config_snapshot["model_spec"])
        config.default_chat_model = "test:initial"
        default = await self.create()
        self.assertEqual(default.config_snapshot["model_spec"], "test:initial")
        selected = await self.create({"workspace": "research"}, {"model_spec": "test:selected", "skills": ["demo", "demo"]})
        self.session.refresh(selected)
        self.assertEqual(selected.title, "新会话")
        self.assertEqual(selected.agent_session_metadata, {"workspace": "research"})
        self.assertEqual(selected.config_snapshot["backend_id"], "leader-backend")
        self.assertEqual(selected.config_snapshot["tool_approval_mode"], "default")
        selected.config_snapshot = {**selected.config_snapshot, "system_prompt": "private"}
        self.session.commit()

        result = await session_service.update_thread(
            self.db, uid=selected.uid, thread_id=selected.thread_id, fields={"metadata"},
            title=None, metadata={"new": True},
        )
        self.assertEqual(result["metadata"], {"new": True})
        self.assertEqual(result["config_snapshot"], {"model_spec": "test:selected", "skills": ["demo"], "preload_skills": []})
        updated = await session_service.update_thread(
            self.db, uid=selected.uid, thread_id=selected.thread_id, fields={"config_snapshot"},
            title=None, metadata=None, config_snapshot={"model_spec": None, "preload_skills": ["demo"]},
        )
        self.session.refresh(selected)
        self.assertEqual(updated["config_snapshot"], {"model_spec": None, "skills": ["demo"], "preload_skills": ["demo"]})
        self.assertEqual(selected.config_snapshot["system_prompt"], "private")
        self.assertEqual(selected.agent_session_metadata, {"new": True})
        self.assertEqual((await self.detail(selected))["thread"]["config_snapshot"], updated["config_snapshot"])

    async def test_forbidden_configuration_never_becomes_a_session_default(self):
        for key in ("backend_id", "tool_approval_mode", "system_prompt", "uid"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                await self.create(config_snapshot={key: "injected"})
        for key in ("backend_id", "model_spec", "model", "skills", "tool_approval_mode", "config_snapshot"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                await self.create(metadata={key: "injected"})
        self.assertEqual(self.session.query(Project).count(), 0)

    async def test_invalid_model_creates_neither_session_nor_project(self):
        for model, error in ((42, ValueError), ("test:missing", LookupError), (" test:selected", LookupError)):
            with self.subTest(model=model), self.assertRaises(error):
                await self.create(config_snapshot={"model_spec": model})
        self.assertEqual(self.session.query(AgentSession).count(), 0)
        self.assertEqual(self.session.query(Project).count(), 0)

    async def test_history_pages_restore_display_order_and_run_models(self):
        thread = await self.create()
        finished = self.run_row(thread, "completed", run_metadata={"source": "web", "config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:initial"}})
        for index, role in enumerate(("user", "user", "assistant"), 1):
            self.session.add(Message(
                id=index, agent_session_id=thread.id, role=role, content=f"消息 {index}", sequence=index,
                agent_run_id=finished.id if index > 1 else None,
            ))
        page = await self.detail(thread)
        self.assertEqual([m["message_id"] for m in page["messages"]], [2, 3])
        self.assertEqual(page["next_before_message_id"], 2)
        self.assertEqual(page["messages"][0]["run"]["metadata"]["source"], "web")
        self.assertEqual(page["messages"][0]["run"]["model_spec"], "test:initial")
        self.assertEqual(page["messages"][0]["attachments"], [])
        self.assertIsNone(page["active_run"])
        self.assertIsNone(page["pending_interaction"])
        self.assertEqual(page["queued_requests"], [])
        self.run_row(thread, "running", run_metadata={"config_snapshot": {"backend_id": "leader-backend", "model_spec": "test:selected"}})
        self.assertEqual((await self.detail(thread))["active_run"]["model_spec"], "test:selected")

    async def test_detail_keeps_steer_first_when_queue_is_paused(self):
        thread = await self.create()
        normal = self.enqueue(thread, "enqueue", 1)
        urgent = self.enqueue(thread, "steer", 2)
        page = await self.detail(thread)
        self.assertEqual(page["queued_requests"], [
            {"request_id": row.request_id, "model_spec": "test:initial", "dispatch_policy": row.dispatch_policy,
             "queue_seq": row.queue_seq, "content": f"question {row.queue_seq}", "created_at": row.created_at}
            for row in (urgent, normal)
        ])
        thread.queue_paused = True
        paused = await self.detail(thread)
        self.assertEqual(paused["queue_state"]["status"], "paused")
        self.assertTrue(paused["queue_state"]["can_continue"])
        self.assertIsNone(paused["queue_state"]["paused_reason"])
        self.assertEqual(paused["queued_requests"], page["queued_requests"])

    async def test_detail_restores_pending_question_from_pre_turn_run(self):
        thread = await self.create()
        questions = [{"question_id": "database", "question": "请选择数据库", "options": [
            {"label": "PostgreSQL", "value": "postgresql"}, {"label": "MySQL", "value": "mysql"},
        ]}]
        run = self.run_row(thread, "interrupted", run_metadata={"interrupt": {"name": "ask_user", "questions": questions}})
        self.assertEqual((await self.detail(thread))["pending_interaction"], {
            "status": "ask_human", "thread_id": thread.thread_id, "run_id": run.id,
            "name": "ask_user", "created_by_run_id": run.id, "questions": questions,
        })

    async def test_detail_orders_attachments_and_omits_deleted_urls(self):
        self.use_offline_signing()
        thread = await self.create()
        for index in (1, 2):
            self.session.add(Message(id=index, agent_session_id=thread.id, role="user", content="附件"))
        for index in (1, 2):
            self.session.add(Attachment(
                id=index, file_id=str(uuid4()), user_id=1, file_name=f"{index}.pdf", content_type="application/pdf",
                file_size=10, object_name=f"objects/{index}", deleted_at=datetime.now(UTC) if index == 1 else None,
            ))
        self.session.flush()
        links = MessageAttachmentRepository(self.db)
        available, deleted = self.session.get(Attachment, 2), self.session.get(Attachment, 1)
        await links.create_links(message_id=1, attachments=[available, deleted])
        await links.create_links(message_id=2, attachments=[available])
        first, second = (await self.detail(thread))["messages"]
        available, deleted = first["attachments"]
        self.assertTrue(available["available"])
        self.assertEqual(urlsplit(available["access_url"]).path, "/attachment/objects/2")
        self.assertFalse(deleted["available"])
        self.assertIsNone(deleted["access_url"])
        self.assertEqual(second["attachments"], [available])

    async def test_active_child_blocks_archive_then_both_queues_are_cancelled(self):
        root, child = await self.create(), await self.create()
        parent = self.run_row(root, "completed")
        self.session.add(AgentSessionRelation(
            parent_agent_session_id=root.id, child_agent_session_id=child.id, uid=root.uid, created_by_run_id=parent.id,
        ))
        active = self.run_row(child, "running")
        requests = [self.enqueue(thread, "enqueue", 1) for thread in (root, child)]
        with self.assertRaises(session_service.ThreadConflictError):
            await session_service.delete_thread(self.db, uid=root.uid, thread_id=root.thread_id)
        self.assertTrue(all(row.deleted_at is None for row in (root, child)))
        active.agent_status = "completed"
        await session_service.delete_thread(self.db, uid=root.uid, thread_id=root.thread_id)
        self.session.expire_all()
        for thread, request in zip((root, child), requests, strict=True):
            self.assertIsNotNone(thread.deleted_at)
            self.assertEqual(request.status, "cancelled")
