"""通过 LangGraph 工具节点验证真实文件和回执，不调用大模型或外部服务。"""

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from docx import Document
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from PIL import Image, ImageDraw

from backend.infrastructure.database.models import AgentRun, AgentSession, User
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.buildin.leader.agent import LeaderAgent
from backend.services.agent_service.buildin.subagents.subagent_graph import SubAgentGraph
from backend.services.agent_service.execution import media_execution
from backend.services.agent_service.repositories import AgentRunExecutionRepository
from backend.services.extension_service.skills.runtime import RuntimeSkill, SkillRuntime
from backend.services.extension_service.tools.builtin.ocr_parse_file import ocr_parse_file
from backend.services.extension_service.tools.service import list_tools
from backend.services.knowledge_service.parsing import OCRException
from backend.services.workspace_service.bindings import open_workdir
from backend.services.workspace_service.paths import skill_view_path, workspace_paths
from test.support.pdf import small_text_pdf
from test.support.sqlite import SQLiteChatTestCase


class OcrParseFileTest(SQLiteChatTestCase):
    async def asyncSetUp(self):
        self.context = BaseContext(uid="u1", thread_id="t1", run_id="run", request_id="request")
        self.context.worker_id = "worker"
        self.context.workdir_path = "projects/demo"
        self.session.add(User(uid="u1", email="ocr@example.test", password_hash="unused"))
        self.session.flush()
        self.session.add(AgentSession(
            id=1, uid="u1", thread_id="t1", agent_id="leader", title="ocr", workdir_path=self.context.workdir_path,
        ))
        self.session.flush()
        self.session.add(AgentRun(
            id="run", uid="u1", agent_session_id=1, thread_id="t1", agent_id="leader",
            request_id="request", agent_status="running", worker_id="worker",
        ))
        self.session.flush()
        self.execution = await AgentRunExecutionRepository(self.db).create_execution(
            "run", worker_id="worker", lease_seconds=300,
        )
        self.session.commit()
        self.enterContext(patch.object(media_execution, "session_context", self.session_context))
        self.root, _ = workspace_paths("u1", "t1")
        self.project = self.root / self.context.workdir_path
        (self.project / "uploads").mkdir(parents=True)
        graph = StateGraph(MessagesState, context_schema=BaseContext)
        graph.add_node("tools", ToolNode([ocr_parse_file], handle_tool_errors=False))
        graph.add_edge(START, "tools")
        self.graph = graph.compile()

    @asynccontextmanager
    async def session_context(self):
        yield self.db

    async def invoke(self, path, **kwargs):
        call = {"name": "ocr_parse_file", "id": "ocr-1", "args": {"file_path": path, **kwargs}}
        response = await self.graph.ainvoke({"messages": [AIMessage(content="", tool_calls=[call])]}, context=self.context)
        message = response["messages"][-1]
        self.assertIsInstance(message, ToolMessage)
        self.assertEqual(message.tool_call_id, "ocr-1")
        return message

    def test_catalog_and_graphs_share_the_registered_tool(self):
        self.assertIn(ocr_parse_file, LeaderAgent.builtin_tools)
        self.assertIn(ocr_parse_file, SubAgentGraph.builtin_tools)
        item = next(tool for tool in list_tools("builtin") if tool.slug == "ocr_parse_file")
        self.assertEqual({arg.name: arg.required for arg in item.args}, {"file_path": True, "ocr_engine": False})

    async def test_no_source_read_or_published_result_after_execution_revocation(self):
        path = "/workspace/secret.docx"
        self.context.worker_id = "former"
        denied = await self.invoke(path)
        self.assertEqual(denied.status, "error")
        self.assertIn("当前会话或运行已不可用", denied.content)

        self.context.worker_id = "worker"
        doc = Document()
        doc.add_paragraph("private text")
        doc.save(self.project / "secret.docx")

        @asynccontextmanager
        async def revoke_after_read():
            yield self.db
            self.execution.worker_id = "replacement"
            self.session.commit()

        with patch.object(media_execution, "session_context", revoke_after_read):
            message = await self.invoke(path)
        self.assertEqual(message.status, "error")
        self.assertIn("未交付", message.content)
        self.assertNotIn("private text", message.content)
        self.assertFalse((self.project / "outputs").exists())

    async def test_real_docx_and_its_picture_are_readable_from_the_bound_workspace(self):
        image = self.root / "photo.png"
        Image.new("RGB", (32, 32), "blue").save(image)
        doc = Document()
        doc.add_paragraph("合同正文" * 320)
        doc.add_picture(str(image))
        doc.add_paragraph("结束标记")
        source = self.project / "uploads/合同 #1.docx"
        doc.save(source)
        path = "/workspace/uploads/合同 #1.docx"
        message = await self.invoke(path)
        self.assertEqual(message.status, "success", message.content)
        data = json.loads(message.content)
        self.assertEqual(data["source_path"], path)
        self.assertRegex(data["parsed_path"], r"^/workspace/outputs/ocr/合同_1_[a-f0-9]{32}/document\.md$")
        files = open_workdir("u1", "projects/demo")
        markdown = files.download(data["parsed_path"]).decode()
        self.assertIn("结束标记", markdown)
        self.assertNotIn("结束标记", message.content)
        self.assertIn("![image](images/figure-001.png)", markdown)
        self.assertTrue(files.download(data["parsed_path"].replace("document.md", "images/figure-001.png")).startswith(b"\x89PNG"))
        self.assertEqual(data["char_count"], len(markdown))
        self.assertTrue(data["truncated"])
        self.assertEqual(data["preview"], markdown[:1200])
        self.assertTrue(source.is_file())
        self.assertFalse((self.root / "outputs").exists())

    async def test_local_ocr_uses_authorized_bytes_and_never_overwrites_a_prior_result(self):
        results = []
        for digits in ("12345678", "20262026"):
            image = Image.new("RGB", (520, 140), "white")
            ImageDraw.Draw(image).text((35, 25), digits, font_size=64, fill="black")
            image.save(self.project / "scan.PNG")
            message = await self.invoke("/workspace/scan.PNG")
            self.assertEqual(message.status, "success", message.content)
            result = json.loads(message.content)
            self.assertEqual(result["ocr_engine"], "rapid_ocr")
            self.assertFalse(result["truncated"])
            self.assertEqual(result["preview"].strip(), digits)
            results.append(self.project / result["parsed_path"].removeprefix("/workspace/"))
        self.assertNotEqual(*results)
        self.assertEqual([path.read_text().strip() for path in results], ["12345678", "20262026"])

    async def test_skill_requires_selection_and_current_revision_and_uses_real_pdf_text(self):
        view = skill_view_path("u1", "leader")
        (view / "manual").mkdir(parents=True)
        (view / "manual/SKILL.md").write_text("instructions")
        (view / "manual/sample.pdf").write_bytes(small_text_pdf())
        view.with_suffix(".json").write_text('{"manual":"v1"}')
        path = "/skill/manual/sample.pdf"
        self.context.skill_runtime = SkillRuntime(str(view))
        self.assertEqual((await self.invoke(path, ocr_engine="disable")).status, "error")
        self.context.skill_runtime = SkillRuntime(str(view), (RuntimeSkill("manual", "说明", "personal", "v1"),))
        message = await self.invoke(path, ocr_engine="disable")
        data = json.loads(message.content)
        self.assertEqual(data["source_path"], path)
        self.assertEqual(data["ocr_engine"], "disable")
        self.assertEqual(data["preview"], "Hello PDF")
        self.assertTrue((self.project / data["parsed_path"].removeprefix("/workspace/")).is_file())
        view.with_suffix(".json").write_text('{"manual":"v2"}')
        self.assertEqual((await self.invoke(path, ocr_engine="disable")).status, "error")
        self.assertEqual(len(list(self.project.rglob("document.md"))), 1)

    async def test_skill_read_waits_for_a_concurrent_revision_change(self):
        import fcntl

        view = skill_view_path("u1", "leader")
        (view / "manual").mkdir(parents=True)
        (view / "manual/SKILL.md").write_text("instructions")
        (view / "manual/data.txt").write_text("新版内容")
        view.with_suffix(".json").write_text('{"manual":"v1"}')
        self.context.skill_runtime = SkillRuntime(str(view), (RuntimeSkill("manual", "说明", "personal", "v1"),))

        # 模拟发布者已换目录、尚未写入新版本号的窗口。
        waiting = threading.Event()
        flock = fcntl.flock

        def signal_then_lock(fd, mode):
            waiting.set()
            flock(fd, mode)

        with view.with_suffix(".lock").open("a") as handle:
            flock(handle, fcntl.LOCK_EX)
            with patch.object(fcntl, "flock", side_effect=signal_then_lock):
                task = asyncio.create_task(self.invoke("/skill/manual/data.txt"))
                self.assertTrue(await asyncio.to_thread(waiting.wait, 5))
                view.with_suffix(".json").write_text('{"manual":"v2"}')
        self.assertEqual((await task).status, "error")
        self.assertFalse((self.project / "outputs").exists())

    async def test_bad_pdf_and_unsupported_image_report_errors_without_publishing(self):
        (self.project / "broken.pdf").write_bytes(b"broken")
        for name in ("broken.pdf", "image.webp"):
            message = await self.invoke(f"/workspace/{name}")
            self.assertEqual(message.status, "error")
            self.assertNotIn(str(self.root), message.content)
        self.assertFalse((self.project / "outputs").exists())

    async def test_rejects_out_of_scope_links_directories_and_oversized_files_before_parsing(self):
        outside = self.root / "private.txt"
        outside.write_text("不应泄漏")
        (self.project / "link.txt").symlink_to(outside)
        (self.project / "folder").symlink_to(self.root, target_is_directory=True)
        (self.project / "directory.txt").mkdir()
        with (self.project / "large.txt").open("wb") as stream:
            stream.truncate(100 * 1024 * 1024 + 1)
        for path in (
            "", str(outside), "relative.txt", "/workspace/../../private.txt", "/workspace/private.txt",
            "/workspace/link.txt", "/workspace/folder/private.txt", "/workspace/directory.txt",
            "/skill/manual/private.txt", "/memory/private.txt", "/workspace/large.txt", "/workspace/unknown.exe",
        ):
            with self.subTest(path=path):
                message = await self.invoke(path)
                self.assertEqual(message.status, "error")
                self.assertNotIn("不应泄漏", message.content)
                self.assertNotIn(str(self.root), message.content)
        self.assertFalse((self.project / "outputs").exists())

    async def test_rejects_nonlocal_engine_and_disabled_image_ocr_and_redacts_failures(self):
        (self.project / "scan.png").write_bytes(b"data")
        with patch("backend.services.knowledge_service.parsing.engines.get_engine") as load:
            for engine in ("disable", "mineru_official", "unknown"):
                self.assertEqual((await self.invoke("/workspace/scan.png", ocr_engine=engine)).status, "error")
            load.assert_not_called()
            for error in (OCRException("private", status_code="load_failed"), RuntimeError("private")):
                load.side_effect = error
                message = await self.invoke("/workspace/scan.png")
                self.assertEqual(message.status, "error")
                self.assertNotIn("private", message.content)
        self.assertFalse((self.project / "outputs").exists())
        self.assertEqual(list(self.root.parent.glob(".ocr-*")), [])

    async def test_output_link_cannot_redirect_publication(self):
        (self.project / "data.txt").write_text("正文")
        (self.project / "outputs").mkdir()
        (self.project / "outputs/ocr").symlink_to(self.root, target_is_directory=True)
        message = await self.invoke("/workspace/data.txt")
        self.assertEqual(message.status, "error")
        self.assertIn("无法保存", message.content)
        self.assertEqual(list(self.root.parent.rglob("document.md")), [])
        self.assertEqual(list(self.root.parent.glob(".ocr-*")), [])

    async def test_cancel_during_recognition_reclaims_staging_without_publishing(self):
        (self.project / "scan.png").write_bytes(b"data")
        started, release = threading.Event(), threading.Event()

        def wait(source, target, params):
            started.set()
            self.assertTrue(release.wait(5))
            self.assertTrue(Path(source).is_file())
            return "临时结果"

        with patch("backend.services.knowledge_service.parsing.engines.get_engine") as load:
            load.return_value.process_file.side_effect = wait
            task = asyncio.create_task(self.invoke("/workspace/scan.png"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                task.cancel()
                await asyncio.sleep(0)
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(list(self.root.parent.glob(".ocr-*")), [])
        self.assertFalse((self.project / "outputs").exists())
