"""不访问外部服务，真实执行工具、SQLite 归属查询和工作区读写。"""

import asyncio
import base64
import json
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from langgraph.errors import NodeCancelledError
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.api.dependencies.auth import get_current_user
from backend.api.router.models.schemas import ModelProviderResponse
from backend.api.router.workspace.sandbox import router
from backend.configs import config
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import Agent, AgentRun, AgentRunExecution, AgentSession, AgentSessionRelation, ModelProvider, User
from backend.services.agent_service.base_state import BaseState
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.leader.context import LeaderAgentContext
from backend.services.agent_service.execution import media_execution
from backend.services.agent_service.repositories import AgentRunExecutionRepository
from backend.services.agent_service.stream_message import ToolEvent
from backend.services.extension_service.tools.builtin import image
from backend.services.extension_service.tools.service import list_tools
from backend.services.model_service import repository, service
from backend.services.model_service.model_provider import image as provider
from test.support.sqlite import AsyncSessionAdapter

# 固定单像素 PNG，用来核对实际写入字节。
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
RESULT = "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/one.png?signature=private"
QWEN = "qwen-image-2.0-pro-2026-04-22"
DASH_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


def response(link=RESULT):
    return httpx.Response(200, json={"output": {"choices": [{"message": {"content": [{"image": link}]}}]}})


class ImageToolTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(config, "save_dir", temp))
        self.enterContext(patch.object(config, "image_model", "dashscope:" + QWEN))
        self.enterContext(patch.object(config, "dashscope_api_key", ""))
        self.root = Path(temp) / "workspaces" / "user" / "project"
        self.root.mkdir(parents=True)
        self.context = LeaderAgentContext(
            uid="user", thread_id="thread", run_id="run", request_id="request", image_model=config.image_model,
        )
        self.context.worker_id = "worker"
        self.context.workdir_path = "project"
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        models = (AgentRun, AgentSession, AgentRunExecution, ModelProvider, Agent, AgentSessionRelation, User)
        AgentRun.metadata.create_all(engine, tables=[m.__table__ for m in models])
        self.session = self.enterContext(Session(engine, expire_on_commit=False))
        self.db = AsyncSessionAdapter(self.session)
        self.thread = AgentSession(
            id=1, uid="user", thread_id="thread", agent_id="leader", title="test", workdir_path="project", deleted_at=None,
        )
        self.run = AgentRun(
            id="run", uid="user", agent_session_id=1, thread_id="thread", agent_id="leader", request_id="request",
            agent_status="running", worker_id="worker",
        )
        self.dash = ModelProvider(
            provider_id="dashscope", name="Qwen", base_url=DASH_URL, api_key="mock-key", is_enabled=True,
            protocol="openai_compatible", enabled_models=[{"model_id": QWEN, "category": "image"}],
        )
        self.user = User(uid="user", email="user@example.com", password_hash="unused")
        self.agent = Agent(slug="leader", backend_id="leader", name="Leader", internal_only=False)
        self.session.add_all([self.thread, self.run, self.dash, self.user, self.agent])
        self.execution = await AgentRunExecutionRepository(self.db).create_execution("run", worker_id="worker", lease_seconds=300)
        self.session.commit()

        @asynccontextmanager
        async def session_context():
            yield self.db

        for module in (media_execution, repository):
            self.enterContext(patch.object(module, "session_context", session_context))

        self.requests = []
        self.responses = []

        async def dispatch(request):
            self.requests.append(request)
            result = self.responses.pop(0)
            return result() if callable(result) else result

        client = partial(httpx.AsyncClient, transport=httpx.MockTransport(dispatch))
        self.enterContext(patch.object(httpx, "AsyncClient", new=client))
        graph = StateGraph(BaseState, context_schema=LeaderAgentContext)
        graph.add_node("tools", ToolNode([image.generate_image, image.edit_image]))
        graph.add_edge(START, "tools")
        graph.add_edge("tools", END)
        self.graph = graph.compile()

    async def invoke(self, name="generate_image", **args):
        call = {"name": name, "args": {"prompt": "山水", **args}, "id": "call", "type": "tool_call"}
        result = await self.graph.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context=self.context)
        message = result["messages"][-1]
        self.assertEqual(message.tool_call_id, "call")
        if message.status == "error":
            self.assertFalse(result.get("artifacts"))
            self.assertNotIn("private", message.content)
            self.assertNotIn("mock-key", message.content)
            self.assertNotIn(str(self.root), message.content)
            return message
        data = json.loads(message.content)
        self.assertEqual(result["artifacts"], [data["path"]])
        self.assertRegex(data["path"], r"^/workspace/outputs/image-[a-f0-9]{32}\.png$")
        self.assertEqual((self.root / data["path"].removeprefix("/workspace/")).read_bytes(), PNG)
        self.assertEqual((data["width"], data["height"]), (1, 1))
        return message

    async def test_catalog_and_explicit_provider_selection(self):
        tools = {item.slug: item for item in list_tools()}
        self.assertIn(image.generate_image, LeaderAgent.builtin_tools)
        self.assertIn(image.edit_image, LeaderAgent.builtin_tools)
        self.assertEqual({arg.name for arg in tools["generate_image"].args}, {"prompt", "size"})
        self.assertEqual({arg.name for arg in tools["edit_image"].args if arg.required}, {"prompt", "source_path"})
        self.dash.enabled_models = []
        with patch.object(service, "_request_json", return_value={"data": [{"id": QWEN}, {"id": "chat"}]}):
            candidates = await service.discover_provider_models(self.db, "dashscope", base_url=DASH_URL)
        self.assertEqual([(m["model_id"], m["category"]) for m in candidates], [("chat", "chat")])
        public = ModelProviderResponse.model_validate(self.dash).model_dump()
        self.assertEqual(public["image_model_option"], QWEN)
        self.assertNotIn("mock-key", str(public))
        with patch.object(self.dash, "base_url", "https://example.com"):
            self.assertNotIn("image_model_option", ModelProviderResponse.model_validate(self.dash).model_dump())
        self.assertEqual(self.dash.enabled_models, [])
        self.assertEqual((await self.invoke()).status, "error")
        self.assertFalse(self.requests)

    async def test_generate_and_edit_real_files_under_session_binding(self):
        self.responses = [response(), httpx.Response(200, content=PNG), response(), httpx.Response(200, content=PNG)]
        first = await self.invoke(size="1536x1024")
        self.assertEqual(first.status, "success", first.content)
        data = json.loads(first.content)
        self.assertEqual(data["operation"], "generate")
        self.assertNotIn("private", first.content)
        post, download = self.requests
        self.assertEqual(str(post.url), "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation")
        self.assertEqual(post.headers["authorization"], "Bearer mock-key")
        self.assertEqual(json.loads(post.content), {
            "model": QWEN, "input": {"messages": [{"role": "user", "content": [{"text": "山水"}]}]},
            "parameters": {"size": "1536*1024", "n": 1},
        })
        self.assertEqual(str(download.url), RESULT)
        self.assertNotIn("authorization", download.headers)
        self.assertNotIn("cookie", download.headers)

        second = await self.invoke("edit_image", source_path=data["path"])
        self.assertEqual(second.status, "success", second.content)
        edited = json.loads(second.content)
        self.assertEqual(edited["operation"], "edit")
        self.assertNotEqual(edited["path"], data["path"])
        self.assertEqual(len(list((self.root / "outputs").iterdir())), 2)
        payload = json.loads(self.requests[2].content)
        self.assertNotIn("size", payload["parameters"])
        source, prompt = payload["input"]["messages"][0]["content"]
        self.assertEqual(prompt["text"], "山水")
        self.assertTrue(source["image"].startswith("data:image/png;base64,"))
        with Image.open(BytesIO(base64.b64decode(source["image"].split(",")[1]))) as decoded:
            self.assertEqual(decoded.size, (1, 1))

    async def test_download_requires_owning_session_and_reads_saved_file(self):
        self.responses = [response(), httpx.Response(200, content=PNG)]
        message = await self.invoke()
        params = {"thread_id": "thread", "path": json.loads(message.content)["path"]}
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db
        async with AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            endpoint = "/api/sandbox/workspace/download"
            self.assertEqual((await client.get(endpoint, params=params)).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="other")
            self.assertEqual((await client.get(endpoint, params=params)).status_code, 404)
            app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(uid="user")
            delivered = await client.get(endpoint, params=params)
            self.assertEqual(delivered.status_code, 200)
            self.assertEqual(delivered.content, PNG)
            self.assertEqual(delivered.headers["cache-control"], "no-store")
            self.assertIn(Path(params["path"]).name, delivered.headers["content-disposition"])

    async def test_openai_json_and_multipart_never_send_filename_or_trailing_data(self):
        self.context.image_model = config.image_model = "openai:gpt-image-1"
        self.session.add(ModelProvider(
            provider_id="openai", name="OpenAI", base_url="https://api.openai.com/v1", api_key="mock-key",
            is_enabled=True, protocol="openai_compatible", enabled_models=[{"model_id": "gpt-image-1", "category": "image"}],
        ))
        self.responses = [httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]}) for _ in range(2)]
        original = self.root / "private-source.png"
        original.write_bytes(PNG + b"private-secret")
        for message in (await self.invoke(), await self.invoke("edit_image", source_path="/workspace/private-source.png")):
            self.assertEqual(message.status, "success", message.content)
        generate, edit = self.requests
        self.assertEqual(str(generate.url), "https://api.openai.com/v1/images/generations")
        self.assertEqual(json.loads(generate.content)["model"], "gpt-image-1")
        self.assertEqual(str(edit.url), "https://api.openai.com/v1/images/edits")
        self.assertIn('name="image"; filename="source.png"', edit.content.decode("latin1"))
        self.assertNotIn(b"private", edit.content)
        self.assertEqual(original.read_bytes(), PNG + b"private-secret")

    async def test_user_thread_run_and_workdir_must_agree_and_lease_must_be_live(self):
        for owner, field, forged in [
            (self.context, "uid", "other"), (self.context, "thread_id", "other"), (self.context, "run_id", "other"),
            (self.context, "worker_id", "former"), (self.context, "request_id", "other"),
            (self.user, "is_active", False), (self.agent, "enabled", False), (self.thread, "cooperation_stopped", True),
            (self.execution, "worker_id", "new"), (self.run, "worker_id", "new"),
            (self.context, "workdir_path", None), (self.thread, "deleted_at", datetime.now(UTC)),
            (self.run, "agent_status", "cancel_requested"), (self.execution, "lease_expires_at", datetime.now(UTC) - timedelta(seconds=1)),
        ]:
            with self.subTest(field=field), patch.object(owner, field, forged):
                self.assertIn("会话或运行", (await self.invoke()).content)
        self.assertFalse(self.requests)

    async def test_replaced_execution_during_source_read_prevents_transfer(self):
        def replace_execution(*_):
            self.execution.id = "replacement"
            return PNG

        with patch.object(image, "_read_source", side_effect=replace_execution):
            result = await self.invoke("edit_image", source_path="/workspace/image.png")
        self.assertIn("会话或运行", result.content)
        self.assertFalse(self.requests)

    async def test_untrusted_or_disabled_model_and_missing_key_do_not_send_requests(self):
        for field, bad in [
            ("base_url", "https://example.com/"), ("protocol", "gemini"), ("is_enabled", False),
            ("enabled_models", [{"model_id": QWEN, "category": "chat"}]), ("api_key", ""),
        ]:
            with self.subTest(field=field), patch.object(self.dash, field, bad):
                self.assertEqual((await self.invoke()).status, "error")
        self.context.image_model = "custom:private"
        self.assertEqual((await self.invoke()).status, "error")
        self.assertFalse(self.requests)

    async def test_block_invalid_files_and_symlinks_before_sending(self):
        (self.root / "private.png").write_bytes(b"invalid")
        (self.root / "link").symlink_to(self.root.parent)
        (self.root / "symlink.png").symlink_to(self.root / "private.png")
        with (self.root / "large.png").open("wb") as large:
            large.truncate(provider.MAX_IMAGE_BYTES + 1)
        for path in [
            "/workspace/../secret.png", "/etc/passwd", "/workspace/link/project/private.png", "/workspace/symlink.png",
            "/workspace/private.png", "/workspace/large.png", "https://example.com/private.png", "data:image/png;base64,abc",
        ]:
            with self.subTest(path=path):
                self.assertIn("单帧", (await self.invoke("edit_image", source_path=path)).content)
        self.assertFalse(self.requests)

    async def test_refuse_output_symlink_before_spending_and_never_overwrite_an_existing_file(self):
        (self.root / "outputs").symlink_to(self.root.parent, target_is_directory=True)
        self.assertEqual((await self.invoke()).status, "error")
        self.assertFalse(self.requests)
        (self.root / "outputs").unlink()
        (self.root / "outputs").mkdir()
        existing = self.root / "outputs" / ("image-" + "0" * 32 + ".png")
        existing.write_bytes(b"original")
        self.responses = [response(), httpx.Response(200, content=PNG)]
        with patch.object(image, "uuid4") as uuid:
            uuid.return_value.hex = "0" * 32
            self.assertEqual((await self.invoke()).status, "error")
        self.assertEqual(existing.read_bytes(), b"original")

    async def test_never_follow_redirects_or_use_arbitrary_result_hosts(self):
        for url in [
            "http://127.0.0.1/private", RESULT.replace("https:", "http:"), RESULT.replace(".com/", ".com.evil.test/"),
            RESULT.replace(".com/", ".com:8443/"), RESULT.replace("https://", "https://private@"),
            "https://other.oss-cn-beijing.aliyuncs.com/path",
        ]:
            with self.subTest(url=url):
                self.responses = [response(url)]
                self.assertIn("受信任", (await self.invoke()).content)
        self.assertTrue(all(request.method == "POST" for request in self.requests))
        self.responses = [response(), httpx.Response(302, headers={"location": "http://localhost/private"})]
        self.assertIn("HTTP 302", (await self.invoke()).content)
        self.assertEqual(str(self.requests[-1].url), RESULT)
        self.assertFalse(list((self.root / "outputs").iterdir()))

    async def test_failed_requests_are_safe_and_never_deliver_invalid_bytes(self):
        for replies in [
            [httpx.Response(400, text="private")], [httpx.Response(200, json={"error": "private"})],
            [response(), httpx.Response(200, content=PNG[:45])], [response(), httpx.Response(200, content=b"")],
            [response(), httpx.Response(200, content=b"private" * 100)],
        ]:
            with self.subTest(replies=replies), patch.object(provider, "MAX_IMAGE_BYTES", 100):
                self.responses = replies
                self.assertEqual((await self.invoke()).status, "error")
        self.assertFalse(list((self.root / "outputs").iterdir()))

    async def test_cancel_during_request_does_not_publish_or_write(self):
        def cancel():
            self.run.agent_status = "cancel_requested"
            return httpx.Response(200, content=PNG)

        self.responses = [response(), cancel]
        self.assertIn("会话或运行", (await self.invoke()).content)
        self.assertFalse(list((self.root / "outputs").iterdir()))

    async def test_cancellation_escapes_and_errors_do_not_reveal_exception_details(self):
        with patch.object(image, "request_image", side_effect=TimeoutError("private")):
            self.assertEqual((await self.invoke()).status, "error")
        with patch.object(image, "request_image", side_effect=asyncio.CancelledError):
            with self.assertRaises(NodeCancelledError) as raised:
                await self.invoke()
            self.assertIsInstance(raised.exception.__cause__, asyncio.CancelledError)

    async def test_event_contains_only_file_delivery_and_metadata(self):
        self.responses = [response(), httpx.Response(200, content=PNG)]
        result = await image.generate_image.coroutine(
            prompt="山水", runtime=image.ToolRuntime(state={}, context=self.context, config={}, store=None, tool_call_id="call", stream_writer=lambda _: None),
        )
        event = ToolEvent.from_data({"event": "tool-finished", "tool_call_id": "call", "output": result})
        self.assertEqual(event.output["status"], "success")
        self.assertEqual(json.loads(event.output["content"])["path"], result.update["artifacts"][0])
        for secret in ("mock-key", "private", "base64", "https://", str(self.root)):
            self.assertNotIn(secret, str(event.output))
