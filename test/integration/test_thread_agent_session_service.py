"""Thread/AgentSession 查询、更新和软删除契约测试。"""

import importlib.util
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from backend.api.router.public_v1.agents import public_agents_router as router
from backend.services.agent_service.sessions import management as thread_service
from test import PROJECT_ROOT

FILE_ID_1 = "759b114e-90d6-42d2-a052-bdccaa40c7b6"
FILE_ID_2 = "123e4567-e89b-42d3-a456-426614174000"


class FakeSession:
    """满足 Service 构造要求的空 Session。"""


class FakeAgentSessionRepository:
    """在内存中模拟 AgentSession Repository。"""

    def __init__(self, agent_session=None) -> None:
        self.agent_session = agent_session
        self.rows = []
        self.messages = []
        self.tree = []
        self.list_arguments = None
        self.deleted_ids = []
        self.created_values = None

    async def create_agent_session(self, **values):
        """记录创建参数并返回新对话。"""
        self.created_values = values
        return SimpleNamespace(
            id=1,
            uid=values["uid"],
            thread_id=values["thread_id"],
            agent_id=values["agent_slug"],
            title=values["title"],
            agent_session_metadata=values["agent_session_metadata"],
            created_at=NOW,
            updated_at=NOW,
            project_id=values.get("project_id"),
            workdir_path=values.get("workdir_path"),
            pinned_at=None,
        )

    async def list_top_level_for_user(self, **values):
        """返回预设对话列表并记录游标参数。"""
        self.list_arguments = values
        return self.rows[: values["limit"]]

    async def get_top_level_for_user(self, **values):
        """返回预设顶层对话。"""
        return self.agent_session

    async def list_messages(self, **values):
        """返回预设消息页。"""
        return self.messages[: values["limit"]]

    async def list_tool_audit_ids(self, **_values):
        return set()

    async def update_agent_session(
        self,
        agent_session,
        *,
        title,
        agent_session_metadata,
        organization=None,
    ):
        """在内存中更新对话。"""
        agent_session.title = title
        agent_session.agent_session_metadata = agent_session_metadata
        if organization:
            if "pinned" in organization:
                agent_session.pinned_at = NOW if organization["pinned"] else None
        agent_session.updated_at = NOW
        return agent_session

    async def list_tree_for_user(self, **values):
        """返回预设根子对话树。"""
        return self.tree

    async def soft_delete_tree(self, **values):
        """记录被软删除的对话 ID。"""
        self.deleted_ids = list(values["agent_session_ids"])


class FakeAgentRunRepository:
    """在内存中模拟 AgentRun Repository。"""

    def __init__(self) -> None:
        self.runs = {}
        self.has_active = False
        self.active_run = None
        self.pending_interaction_run = None
        self.latest_top_level_run = None

    async def get_agent_session_runs(self, **values):
        """返回预设 Run 映射。"""
        return {
            run_id: self.runs[run_id]
            for run_id in values["run_ids"]
            if run_id in self.runs
        }

    async def has_active_for_agent_sessions(self, **values):
        """返回预设活动 Run 状态。"""
        return self.has_active

    async def get_latest_active_for_thread(self, **_values):
        return self.active_run

    async def get_pending_interaction_run(self, **_values):
        return self.pending_interaction_run

    async def get_latest_top_level_for_thread(self, **_values):
        return self.latest_top_level_run


class FakeAgentRunRequestQueueRepository:
    """在内存中模拟 AgentRunRequestQueue Repository。"""

    def __init__(self) -> None:
        self.queued: list[SimpleNamespace] = []
        self.cancelled_threads: list[tuple[str, str]] = []

    async def list_queued_for_thread(self, _thread_id: str, *, uid: str):
        return [item for item in self.queued if getattr(item, "uid", uid) == uid]

    async def cancel_all_queued_for_thread(self, thread_id: str, *, uid: str) -> int:
        self.cancelled_threads.append((thread_id, uid))
        return 0


class FakeMessageAttachmentRepository:
    """在内存中模拟 MessageAttachment Repository。"""

    def __init__(self) -> None:
        self.rows = []
        self.requested_message_ids = None

    async def list_attachments_by_message_ids(self, message_ids):
        self.requested_message_ids = list(message_ids)
        return self.rows


class FakeStorage:
    """记录 Thread 详情生成附件访问 URL 的调用。"""

    def __init__(self) -> None:
        self.access_calls = []

    async def create_file_access_url(self, bucket_name, object_name):
        self.access_calls.append((bucket_name, object_name))
        return f"https://files/{object_name}"


class FakeUserRepository:
    """返回固定用户。"""

    async def get_by_uid(self, uid):
        """返回请求 UID 对应的用户。"""
        return SimpleNamespace(uid=uid)


class FakeAgentRepository:
    """返回固定顶层 Agent。"""

    def __init__(self):
        self.agent_config = {"model_spec": "dashscope:qwen3.8-max"}

    async def get_by_slug_for_run_type(self, *, slug, run_type):
        """返回请求的顶层 Agent。"""
        return SimpleNamespace(
            slug=slug,
            backend_id="leader-backend",
            role=run_type,
            agent_config=self.agent_config,
        )


NOW = datetime(2026, 8, 3, 10, 0, tzinfo=UTC)


def make_agent_session(
    agent_session_id: int,
    *,
    metadata: dict | None = None,
) -> SimpleNamespace:
    """构造测试 AgentSession。"""
    return SimpleNamespace(
        id=agent_session_id,
        queue_paused=False,
        project_id=None,
        workdir_path=None,
        pinned_at=None,
        uid="user-1",
        thread_id=f"thread-{agent_session_id}",
        agent_id="leaderagent",
        title=f"对话 {agent_session_id}",
        agent_session_metadata=metadata or {"backend_id": "system-backend"},
        created_at=NOW,
        updated_at=NOW,
    )


def make_message(
    message_id: int,
    *,
    role: str,
    run_id: str | None,
) -> SimpleNamespace:
    """构造测试 Message。"""
    return SimpleNamespace(
        id=message_id,
        agent_run_id=run_id,
        role=role,
        content=f"消息 {message_id}",
        msg_metadata={},
        tool_calls=[],
        image_content=None,
        message_type="text",
        status="completed",
        request_id="request-1",
        sequence=message_id,
        started_at=NOW + timedelta(minutes=message_id),
        finished_at=NOW + timedelta(minutes=message_id),
        duration_ms=None,
        execution_status="completed",
        created_at=NOW + timedelta(minutes=message_id),
        updated_at=NOW + timedelta(minutes=message_id),
    )


class ThreadFunctionTest(unittest.IsolatedAsyncioTestCase):
    """验证 thread_service 模块函数的公开用例契约。"""

    def setUp(self) -> None:
        self.db = FakeSession()
        self.enterContext(patch("backend.services.agent_service.sessions.management.AgentTurnRepository.list_current_views", AsyncMock(return_value={})))
        self.enterContext(patch("backend.services.agent_service.sessions.public_items.AgentMessageRepository", side_effect=lambda _: self.agent_sessions))
        self.enterContext(patch("backend.services.agent_service.sessions.public_items.AgentRunRepository", side_effect=lambda _: self.runs))
        self.agent_sessions = FakeAgentSessionRepository()
        self.runs = FakeAgentRunRepository()
        self.requests = FakeAgentRunRequestQueueRepository()
        self.message_attachments = FakeMessageAttachmentRepository()
        self.users = FakeUserRepository()
        self.agents = FakeAgentRepository()
        self.storage = FakeStorage()
        async def _resolve(_db, model_ref, *, category):
            if not isinstance(model_ref, str) or model_ref != model_ref.strip() or ":" not in model_ref:
                raise ValueError("模型引用必须为 provider_id:model_id")
            return SimpleNamespace(model_ref=model_ref, category=category)

        self.resolve_model = AsyncMock(side_effect=_resolve)
        patches = (
            patch.object(thread_service, "create_implicit_project", return_value=SimpleNamespace(
                project_id="implicit-1", workdir_path="projects/test",
            )),
            patch(
                "backend.services.agent_service.sessions.management.AgentSessionRepository",
                return_value=self.agent_sessions,
            ),
            patch(
                "backend.services.agent_service.sessions.management.AgentRunRepository",
                return_value=self.runs,
            ),
            patch(
                "backend.services.agent_service.sessions.management.AgentRunRequestQueueRepository",
                return_value=self.requests,
            ),
            patch(
                "backend.services.agent_service.sessions.public_items.MessageAttachmentRepository",
                return_value=self.message_attachments,
            ),
            patch(
                "backend.services.identity_service.accounts.UserRepository",
                return_value=self.users,
            ),
            patch(
                "backend.services.agent_service.sessions.management.AgentRepository",
                return_value=self.agents,
            ),
            patch(
                "backend.services.agent_service.sessions.public_items.get_storage",
                return_value=self.storage,
            ),
            patch.object(
                thread_service,
                "get_enabled_model",
                new=self.resolve_model,
            ),
        )
        for current_patch in patches:
            current_patch.start()
            self.addCleanup(current_patch.stop)

    async def test_create_thread_protects_backend_metadata(self) -> None:
        """创建对话时由服务端覆盖 backend_id。"""
        agent_session = await thread_service.create_thread(
            self.db,
            uid="user-1",
            agent_id="leaderagent",
            title="  新会话  ",
            metadata={"backend_id": "client", "workspace": "research", "model_spec": "dashscope:qwen3.8-max"},
        )

        self.assertEqual("新会话", agent_session.title)
        self.assertEqual(
            "leader-backend",
            agent_session.agent_session_metadata["backend_id"],
        )
        self.assertEqual("dashscope:qwen3.8-max", agent_session.agent_session_metadata["model_spec"])

    async def test_create_thread_prefers_selected_model_and_preserves_client_metadata(self):
        metadata = {"model_spec": "deepseek:deepseek-v4-flash", "workspace": "research"}
        agent_session = await thread_service.create_thread(
            self.db, uid="user-1", agent_id="leaderagent", title=None, metadata=metadata,
        )
        self.assertEqual(agent_session.agent_session_metadata["model_spec"], "deepseek:deepseek-v4-flash")
        self.assertEqual(agent_session.agent_session_metadata["workspace"], "research")
        self.assertNotIn("backend_id", metadata)

    async def test_configured_default_is_used_only_for_unselected_new_chats(self):
        with patch.object(thread_service.config, "default_chat_model", "provider:preferred"):
            for metadata, expected in ((None, "provider:preferred"), ({"model_spec": "provider:selected"}, "provider:selected")):
                session = await thread_service.create_thread(
                    self.db, uid="user-1", agent_id="leaderagent", title=None, metadata=metadata,
                )
                self.assertEqual(session.agent_session_metadata["model_spec"], expected)

    async def test_create_thread_without_model_leaves_binding_empty(self):
        self.enterContext(patch.object(thread_service.config, "default_chat_model", ""))
        self.agents.agent_config = {}
        agent_session = await thread_service.create_thread(
            self.db, uid="user-1", agent_id="leaderagent", title=None, metadata=None,
        )
        self.assertNotIn("model_spec", agent_session.agent_session_metadata)
        self.resolve_model.assert_not_awaited()

    async def test_invalid_thread_model_is_rejected_before_creation(self):
        self.resolve_model.side_effect = ValueError("聊天模型未配置")
        for model in (42, "unknown:model", " deepseek:deepseek-v4-flash"):
            with self.subTest(model=model), self.assertRaises(ValueError):
                await thread_service.create_thread(
                    self.db, uid="user-1", agent_id="leaderagent", title=None, metadata={"model_spec": model},
                )
        self.assertIsNone(self.agent_sessions.created_values)

    async def test_list_threads_returns_stable_cursor(self) -> None:
        """列表只返回 limit 条并按最后一项生成游标。"""
        first = make_agent_session(2)
        second = make_agent_session(1)
        self.agent_sessions.rows = [
            (first, NOW + timedelta(minutes=2)),
            (second, NOW + timedelta(minutes=1)),
        ]

        result = await thread_service.list_threads(
            self.db,
            uid="user-1",
            limit=1,
            query="  检索  ",
        )

        self.assertEqual(["thread-2"], [item["thread_id"] for item in result["items"]])
        self.assertIsNotNone(result["next_cursor"])
        activity_at, agent_session_id, pinned_at = thread_service._decode_cursor(
            result["next_cursor"]
        )
        self.assertEqual(NOW + timedelta(minutes=2), activity_at)
        self.assertEqual(2, agent_session_id)
        self.assertIsNone(pinned_at)
        self.assertEqual("检索", self.agent_sessions.list_arguments["query"])

    def test_list_cursor_rejects_non_object_payload(self) -> None:
        """列表游标必须包含约定的 JSON 对象。"""
        with self.assertRaisesRegex(ValueError, "无效的对话列表游标"):
            thread_service._decode_cursor("W10")

    async def test_detail_returns_messages_in_display_order_with_run(self) -> None:
        """详情返回最新消息页并在响应中恢复为正序。"""
        self.agent_sessions.agent_session = make_agent_session(1)
        self.agent_sessions.messages = [
            make_message(3, role="assistant", run_id="run-1"),
            make_message(2, role="user", run_id="run-1"),
            make_message(1, role="user", run_id=None),
        ]
        self.runs.runs["run-1"] = SimpleNamespace(
            id="run-1",
            run_type="chat",
            agent_status="completed",
            created_by_run_id=None,
            run_metadata={"source": "web"},
            started_at=NOW,
            finished_at=NOW + timedelta(minutes=3),
        )

        result = await thread_service.get_thread_detail(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            message_limit=2,
        )

        self.assertEqual([2, 3], [item["message_id"] for item in result["messages"]])
        self.assertEqual(2, result["next_before_message_id"])
        self.assertEqual(
            {"source": "web"},
            result["messages"][0]["run"]["metadata"],
        )
        self.assertIsNone(result["messages"][0]["run"]["model_spec"])
        self.assertEqual([], result["messages"][0]["attachments"])
        self.assertEqual(
            [3, 2],
            self.message_attachments.requested_message_ids,
        )
        self.assertIsNone(result["active_run"])
        self.assertIsNone(result["pending_interaction"])
        self.assertEqual([], result["queued_requests"])

    async def test_detail_exposes_top_level_model_spec_on_run_and_active_run(self) -> None:
        self.agent_sessions.agent_session = make_agent_session(1)
        self.agent_sessions.messages = [make_message(1, role="assistant", run_id="run-1")]
        self.runs.runs["run-1"] = SimpleNamespace(
            id="run-1",
            run_type="chat",
            agent_status="completed",
            created_by_run_id=None,
            run_metadata={"model_spec": "dashscope:qwen3.8-max", "source": "web"},
            started_at=NOW,
            finished_at=NOW + timedelta(minutes=1),
        )
        self.runs.active_run = SimpleNamespace(
            id="run-active",
            run_type="chat",
            agent_status="running",
            created_by_run_id=None,
            run_metadata={"model_spec": "deepseek:deepseek-v4-flash"},
            started_at=NOW,
            finished_at=None,
        )

        result = await thread_service.get_thread_detail(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            message_limit=10,
        )

        self.assertEqual("dashscope:qwen3.8-max", result["messages"][0]["run"]["model_spec"])
        self.assertEqual("deepseek:deepseek-v4-flash", result["active_run"]["model_spec"])

    async def test_detail_returns_queued_requests_from_waiting_area(self) -> None:
        self.agent_sessions.agent_session = make_agent_session(1)
        self.requests.queued = [
            SimpleNamespace(
                request_id="req-steer",
                agent_request_config={"model_spec": "dashscope:qwen3.8-max"},
                uid="user-1",
                dispatch_policy="steer",
                queue_seq=2,
                created_at=NOW,
                trigger_message=SimpleNamespace(content="urgent question"),
            ),
            SimpleNamespace(
                request_id="req-enqueue",
                agent_request_config={"model_spec": "deepseek:deepseek-v4-flash"},
                uid="user-1",
                dispatch_policy="enqueue",
                queue_seq=1,
                created_at=NOW,
                trigger_message=SimpleNamespace(content="normal question"),
            ),
        ]

        result = await thread_service.get_thread_detail(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            message_limit=10,
        )

        self.assertEqual(
            [
                {
                    "request_id": "req-steer",
                    "model_spec": "dashscope:qwen3.8-max",
                    "dispatch_policy": "steer",
                    "queue_seq": 2,
                    "content": "urgent question",
                    "created_at": NOW,
                },
                {
                    "request_id": "req-enqueue",
                    "model_spec": "deepseek:deepseek-v4-flash",
                    "dispatch_policy": "enqueue",
                    "queue_seq": 1,
                    "content": "normal question",
                    "created_at": NOW,
                },
            ],
            result["queued_requests"],
        )

        self.agent_sessions.agent_session.queue_paused = True
        paused = await thread_service.get_thread_detail(
            self.db, uid="user-1", thread_id="thread-1", message_limit=10,
        )
        self.assertEqual(paused["queue_state"]["status"], "paused")
        self.assertTrue(paused["queue_state"]["can_continue"])
        self.assertIsNone(paused["queue_state"]["paused_reason"])
        self.assertEqual(paused["queued_requests"], result["queued_requests"])

    async def test_detail_returns_pending_ask_user_interaction(self) -> None:
        self.agent_sessions.agent_session = make_agent_session(1)
        self.runs.pending_interaction_run = SimpleNamespace(
            id="parent-run",
            thread_id="thread-1",
            run_metadata={
                "interrupt": {
                    "name": "ask_user",
                    "questions": [{
                        "question_id": "database",
                        "question": "请选择数据库",
                        "options": [{"label": "PostgreSQL", "value": "postgresql"}, {"label": "MySQL", "value": "mysql"}],
                    }],
                }
            },
        )

        result = await thread_service.get_thread_detail(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            message_limit=10,
        )

        self.assertEqual(
            {
                "status": "ask_human",
                "thread_id": "thread-1",
                "run_id": "parent-run",
                "name": "ask_user",
                "created_by_run_id": "parent-run",
                "questions": [{
                    "question_id": "database",
                    "question": "请选择数据库",
                    "options": [{"label": "PostgreSQL", "value": "postgresql"}, {"label": "MySQL", "value": "mysql"}],
                }],
            },
            result["pending_interaction"],
        )

    async def test_detail_batch_loads_ordered_message_attachments(self) -> None:
        """详情按消息和 position 回读附件，并复用同一附件 URL。"""
        self.agent_sessions.agent_session = make_agent_session(1)
        self.agent_sessions.messages = [
            make_message(2, role="assistant", run_id=None),
            make_message(1, role="user", run_id=None),
        ]
        available = SimpleNamespace(
            id=5,
            file_id=FILE_ID_1,
            file_name="需求.pdf",
            content_type="application/pdf",
            file_size=1024,
            object_name=f"save/attachments/{FILE_ID_1}",
            deleted_at=None,
        )
        deleted = SimpleNamespace(
            id=6,
            file_id=FILE_ID_2,
            file_name="旧图.png",
            content_type="image/png",
            file_size=2048,
            object_name=f"save/attachments/{FILE_ID_2}",
            deleted_at=NOW,
        )
        self.message_attachments.rows = [
            (SimpleNamespace(message_id=1, position=0), available),
            (SimpleNamespace(message_id=1, position=1), deleted),
            (SimpleNamespace(message_id=2, position=0), available),
        ]

        result = await thread_service.get_thread_detail(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            message_limit=10,
        )

        first, second = result["messages"]
        self.assertEqual(
            [str(FILE_ID_1), str(FILE_ID_2)],
            [item["file_id"] for item in first["attachments"]],
        )
        self.assertTrue(first["attachments"][0]["available"])
        self.assertFalse(first["attachments"][1]["available"])
        self.assertIsNone(first["attachments"][1]["access_url"])
        self.assertEqual(
            [str(FILE_ID_1)],
            [item["file_id"] for item in second["attachments"]],
        )
        self.assertEqual(
            [
                (
                    "attachment",
                    f"save/attachments/{FILE_ID_1}",
                )
            ],
            self.storage.access_calls,
        )

    async def test_update_replaces_user_metadata_and_preserves_backend(self) -> None:
        """更新 metadata 时保留系统 backend_id。"""
        agent_session = make_agent_session(
            1,
            metadata={"backend_id": "system-backend", "old": True},
        )
        self.agent_sessions.agent_session = agent_session

        result = await thread_service.update_thread(
            self.db,
            uid="user-1",
            thread_id="thread-1",
            fields={"metadata"},
            title=None,
            metadata={"backend_id": "client", "new": True},
        )

        self.assertNotIn("summary", result)
        self.assertEqual(
            {"backend_id": "system-backend", "new": True},
            result["metadata"],
        )

    async def test_delete_rejects_active_run_then_soft_deletes_tree(self) -> None:
        """活动 Run 阻止删除，终态后删除根子对话。"""
        agent_session = make_agent_session(1)
        child = make_agent_session(2)
        self.agent_sessions.agent_session = agent_session
        self.agent_sessions.tree = [agent_session, child]
        self.runs.has_active = True

        with self.assertRaises(thread_service.ThreadConflictError):
            await thread_service.delete_thread(
                self.db,
                uid="user-1",
                thread_id="thread-1",
            )
        self.assertEqual([], self.agent_sessions.deleted_ids)

        self.runs.has_active = False
        await thread_service.delete_thread(
            self.db,
            uid="user-1",
            thread_id="thread-1",
        )
        self.assertEqual([1, 2], self.agent_sessions.deleted_ids)
        self.assertEqual(
            [("thread-1", "user-1"), ("thread-2", "user-1")],
            self.requests.cancelled_threads,
        )

    def test_router_exposes_thread_crud(self) -> None:
        """Router 暴露统一 Thread 资源的 CRUD 方法。"""
        methods_by_path: dict[str, set[str]] = {}
        for route in router.routes:
            if hasattr(route, "methods"):
                methods_by_path.setdefault(route.path, set()).update(route.methods)

        self.assertIn("POST", methods_by_path["/v1/agents/sessions"])
        self.assertIn("GET", methods_by_path["/v1/agents/sessions"])
        self.assertIn("GET", methods_by_path["/v1/agents/sessions/{session_id}"])
        self.assertIn("POST", methods_by_path["/v1/agents/sessions/{session_id}"])
        self.assertIn("POST", methods_by_path["/v1/agents/sessions/{session_id}/archive"])


class DropConversationSummaryMigrationTest(unittest.TestCase):
    """验证 0033 迁移删除与回滚 conversation.summary 时保留已有会话行。"""

    def test_upgrade_idempotent_and_downgrade_preserves_conversations(self) -> None:
        path = (
            PROJECT_ROOT
            / "migrate/versions/0033_drop_conversation_summary.py"
        )
        spec = importlib.util.spec_from_file_location("drop_conversation_summary_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        engine = sa.create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE conversation ("
                "id INTEGER PRIMARY KEY, "
                "uid VARCHAR(64) NOT NULL, "
                "title VARCHAR(255) NOT NULL, "
                "summary TEXT)"
            )
            connection.exec_driver_sql(
                "INSERT INTO conversation (id, uid, title, summary) "
                "VALUES (1, 'user-1', 'Keep me', 'Legacy summary')"
            )
            with patch.object(
                migration, "op", Operations(MigrationContext.configure(connection))
            ):
                migration.upgrade()
                columns_after_upgrade = {
                    col["name"]
                    for col in sa.inspect(connection).get_columns("conversation")
                }
                self.assertNotIn("summary", columns_after_upgrade)
                self.assertEqual(
                    ("user-1", "Keep me"),
                    tuple(
                        connection.exec_driver_sql(
                            "SELECT uid, title FROM conversation WHERE id = 1"
                        ).one()
                    ),
                )

                # 幂等性：列已不存在时再次执行 upgrade 不应报错
                migration.upgrade()
                self.assertNotIn(
                    "summary",
                    {
                        col["name"]
                        for col in sa.inspect(connection).get_columns("conversation")
                    },
                )

                migration.downgrade()
                columns_after_downgrade = {
                    col["name"]: col
                    for col in sa.inspect(connection).get_columns("conversation")
                }
                self.assertIn("summary", columns_after_downgrade)
                self.assertTrue(columns_after_downgrade["summary"]["nullable"])
                self.assertEqual(
                    ("user-1", "Keep me", None),
                    tuple(
                        connection.exec_driver_sql(
                            "SELECT uid, title, summary FROM conversation WHERE id = 1"
                        ).one()
                    ),
                )


if __name__ == "__main__":
    unittest.main()
