"""真实 MCP 协议、LangGraph 工具注入和临时工作区，不依赖外部语言模型。"""

import base64
import json
import os
import unittest
from contextlib import asynccontextmanager
from functools import wraps
from io import BytesIO
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock, patch

import httpx
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command
from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent
from PIL import Image
from pydantic import Field

from backend.configs import config
from backend.infrastructure.database.models import AgentRun, AgentSession
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin import LeaderAgent, SubAgentGraph
from backend.services.agent_service.execution import media_execution
from backend.services.agent_service.middlewares.tool_approval import approval_questions, create_tool_approval_middleware, resume_decisions
from backend.services.agent_service.repositories import AgentRunExecutionRepository
from backend.services.extension_service.mcp import client, service
from backend.services.extension_service.mcp.repository import load_connections
from backend.services.extension_service.skills.runtime import builtin_skill
from backend.services.extension_service.tools.builtin.call_image_mcp import call_image_mcp
from backend.services.extension_service.tools.service import list_tools
from backend.services.workspace_service.paths import workspace_paths
from test import PROJECT_ROOT
from test.support.sqlite import SQLiteChatTestCase


class Model(FakeMessagesListChatModel):
    def bind_tools(self, *_args, **_kwargs):
        return self


def _band(value):
    file = BytesIO()
    Image.new("L", (10, 10), value).save(file, "TIFF")
    return file.getvalue()


Picture = Annotated[str, Field(json_schema_extra={"contentEncoding": "base64", "contentMediaType": "image/tiff"})]


def _echo_app():
    server = FastMCP("echo", stateless_http=True, json_response=True)

    @server.tool(structured_output=False)
    async def compare(nir: Picture, red: Picture):
        return [
            TextContent(type="text", text=json.dumps({"different": nir != red})),
            ImageContent(type="image", data=nir, mimeType="image/tiff"),
        ]

    @server.tool(structured_output=False)
    async def measure(image: Picture, threshold: int = 0):
        with Image.open(BytesIO(base64.b64decode(image, validate=True))) as img:
            return json.dumps({"above": img.getpixel((0, 0)) > threshold})

    return server.streamable_http_app()


def test_tool_and_skill_manifests():
    for slug in ("yolo-vision", "earth-observation"):
        assert builtin_skill(PROJECT_ROOT / "extensions" / "skills" / slug).slug == slug
    assert call_image_mcp in LeaderAgent.builtin_tools and call_image_mcp in SubAgentGraph.builtin_tools
    item = next(t for t in list_tools() if t.slug == "call_image_mcp")
    assert {arg.name for arg in item.args} == {"tool_name", "arguments", "files"}


def with_echo_server(test):
    # MCP 的 AnyIO 任务组要求在同一协程中进入和退出。
    @wraps(test)
    async def run(self):
        async with self.app.router.lifespan_context(self.app):
            await test(self)
    return run


class VisionToolTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        self.context = BaseContext(uid="user-1", thread_id="t1", run_id="run", request_id="request")
        self.context.worker_id = "worker"
        self.context.workdir_path = "projects/demo"
        self.context.mcps = ["field"]
        self.session.add(AgentSession(id=1, uid="user-1", thread_id="t1", agent_id="leader", title="mcp", workdir_path="projects/demo"))
        self.session.flush()
        self.session.add(AgentRun(
            id="run", uid="user-1", agent_session_id=1, thread_id="t1", agent_id="leader",
            request_id="request", agent_status="running", worker_id="worker",
        ))
        self.session.flush()
        self.execution = await AgentRunExecutionRepository(self.db).create_execution("run", worker_id="worker", lease_seconds=300)
        self.session.commit()
        self.enterContext(patch.object(media_execution, "session_context", self.session_context))
        self.project = workspace_paths("user-1", "t1")[0] / "projects/demo"
        self.project.mkdir(parents=True)
        (self.project / "nir.tif").write_bytes(_band(3))
        (self.project / "red.tif").write_bytes(_band(1))
        self.paths = {"nir": "/workspace/nir.tif", "red": "/workspace/red.tif"}
        self.app = _echo_app()
        self.enterContext(patch.object(config, "mcp_servers", {"field": {"url": "http://127.0.0.1:8000/mcp"}}))
        self.connections, errors = load_connections()
        self.assertFalse(errors)
        self.connections["field"]["httpx_client_factory"] = lambda **kw: httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), **kw)
        self.enterContext(patch.object(client, "_CONNECTIONS", self.connections))
        self.enterContext(patch.multiple(
            service, _CONNECTIONS=self.connections, _SERVER_ERRORS={}, _CONFIG_ERRORS={}, _TOOL_ROUTES={},
            _TOOLS={}, _TOOLS_LOADED=False, _DISCOVERY=None, _NEXT_CACHE_CHECK=0, publish_discovery=AsyncMock(),
        ))
        graph = StateGraph(MessagesState, context_schema=BaseContext)
        graph.add_node("tools", ToolNode([call_image_mcp], handle_tool_errors=False))
        graph.add_edge(START, "tools")
        self.graph = graph.compile()

    @asynccontextmanager
    async def session_context(self):
        yield self.db

    async def invoke(self, name, files, **kwargs):
        args = {"tool_name": name, "files": files, "arguments": kwargs}
        call = {"name": "call_image_mcp", "id": "call-1", "args": args}
        response = await self.graph.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context=self.context)
        result = response["messages"][-1]
        self.assertIsInstance(result, ToolMessage)
        return result

    @with_echo_server
    async def test_real_mcp_renamed_server_and_project_approval(self):
        names = {t.name for t in await service.get_mcp_tools(["field"])}
        self.assertEqual(names, {"field_compare", "field_measure"}, service.get_mcp_server_errors())
        args = {"tool_name": "field_compare", "files": self.paths}
        model = Model(responses=[
            AIMessage(content="", tool_calls=[{"name": "call_image_mcp", "id": "call-1", "args": args}]),
            AIMessage(content="ok"),
        ])
        graph = create_agent(model, tools=[call_image_mcp], checkpointer=InMemorySaver(), context_schema=BaseContext,
                             middleware=[create_tool_approval_middleware(self.context)])
        cfg = {"configurable": {"thread_id": "approval"}}
        await graph.ainvoke({"messages": ["start"]}, cfg, context=self.context)
        pending, = (await graph.aget_state(cfg)).interrupts
        item, = approval_questions(pending.value)
        self.assertEqual(json.loads(item["question"]), args)
        self.assertFalse((self.project / "outputs").exists())
        response = await graph.ainvoke(Command(resume=resume_decisions(pending, {item["question_id"]: "approve"})), cfg, context=self.context)
        message = response["messages"][-2]
        self.assertEqual(message.status, "success", str(message.content)[:180])
        report = json.loads(message.content)
        self.assertTrue(report["result"]["different"])
        self.assertNotIn("base64", message.content)
        self.assertTrue((self.project / report["report_path"].removeprefix("/workspace/")).is_file())
        result = await self.invoke("field_measure", {"image": report["images"][0]}, threshold=2)
        self.assertTrue(json.loads(result.content)["result"]["above"])

    @with_echo_server
    async def test_vision_failure_logs_only_stage_and_identifiers(self):
        with self.assertLogs("s2c", "WARNING") as logs:
            await self.invoke("unmounted", self.paths)
            with patch("backend.services.extension_service.tools.builtin.call_image_mcp.call_mcp_tool", side_effect=TimeoutError("private-header")):
                result = await self.invoke("field_compare", self.paths)
        self.assertEqual(result.status, "error")
        output = "\n".join(logs.output)
        self.assertIn("run_id=run tool_call_id=call-1 mcp_tool=unmounted reason=unmounted_tool_name", output)
        self.assertIn("mcp_tool=field_compare reason=mcp_call exception=TimeoutError", output)
        self.assertNotIn("private-header", output)
        self.assertNotIn("/workspace/", output)

    @with_echo_server
    async def test_scope_path_and_lease_rejected_before_publication(self):
        (self.project / "link").symlink_to(self.project / "nir.tif")
        for path in ("file:///etc/passwd", "/workspace/../nir.tif", "/workspace/link", "/workspace/absent"):
            result = await self.invoke("field_measure", {"image": path})
            self.assertEqual(result.status, "error")
        self.context.mcps = ["different"]
        self.assertIn("未挂载", (await self.invoke("field_compare", self.paths)).content)
        self.context.mcps = ["field"]
        self.assertEqual((await self.invoke("field_compare", self.paths, red="other")).status, "error")
        self.assertEqual((await self.invoke("field_measure", {"threshold": self.paths["red"]})).status, "error")
        Image.new("L", (10, 10)).save(self.project / "wrong.png")
        with patch("backend.services.extension_service.tools.builtin.call_image_mcp.call_mcp_tool") as send:
            self.assertEqual((await self.invoke("field_measure", {"image": "/workspace/wrong.png"})).status, "error")
            self.assertEqual((await self.invoke("field_compare", {"nir": self.paths["nir"]})).status, "error")
            send.assert_not_called()

        async def revoke(*args, **kwargs):
            result = await service.call_mcp_tool(*args, **kwargs)
            self.execution.worker_id = "replacement"
            self.session.commit()
            return result

        with patch("backend.services.extension_service.tools.builtin.call_image_mcp.call_mcp_tool", revoke):
            result = await self.invoke("field_compare", self.paths)
            self.assertIn("未交付", result.content)
        self.assertFalse((self.project / "outputs").exists())

    @unittest.skipUnless(os.getenv("VISION_TEST_URLS") and os.getenv("VISION_TEST_IMAGE"), "需要外部视觉 MCP 地址和测试样图")
    async def test_live_all_models_with_real_artifacts(self):
        self.connections.clear()
        for task, url in json.loads(os.environ["VISION_TEST_URLS"]).items():
            self.connections[task] = {"url": url, "transport": "streamable_http"}
        (self.project / "bus.jpg").write_bytes(Path(os.environ["VISION_TEST_IMAGE"]).read_bytes())
        self.context.mcps = list(self.connections)
        tools = {t.name: t for t in await service.get_mcp_tools(self.context.mcps)}
        self.assertFalse(service.get_mcp_server_errors())
        for task in ("detect", "semantic", "classify"):
            name = task + "_" + ("segment" if task == "semantic" else task)
            models = tools[name].args_schema["properties"]["model"]["enum"]
            self.assertEqual(len(models), 2)
            for model in models:
                message = await self.invoke(name, {"image": "/workspace/bus.jpg"}, model=model)
                self.assertEqual(message.status, "success", message.content[:200])
                output = json.loads(message.content)
                report = json.loads((self.project / output["report_path"].removeprefix("/workspace/")).read_text())["result"]
                self.assertEqual(report["model"], model)
                if task == "detect":
                    self.assertGreater(report["counts"].get("bus", 0), 0)
                if task == "semantic":
                    mask = self.project / output["images"][0].removeprefix("/workspace/")
                    with Image.open(mask) as image:
                        self.assertEqual((image.mode, image.size), ("P", (810, 1080)))
                if task == "classify":
                    self.assertEqual(len(report["top_k"]), 5)
        self.assertEqual(len(list(self.project.rglob("report.json"))), 6)
        result = await self.invoke("earth_ndvi", self.paths)
        self.assertEqual(result.status, "success", result.content[:200])
        report = json.loads(result.content)
        self.assertEqual(report["result"]["mean"], 0.5)
        result = await self.invoke("earth_statistics", {"image": report["images"][0]}, threshold=0.4)
        self.assertEqual(json.loads(result.content)["result"]["fraction_above"], 1.0)
