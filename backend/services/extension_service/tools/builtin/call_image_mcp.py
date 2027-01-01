"""把用户选择的工作区图像传给本轮已挂载的公共 MCP，校验并交付返回产物。"""

import asyncio
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import BaseModel, Field

from backend.infrastructure.observability import log_identifier, logger
from backend.services.agent_service import BaseContext
from backend.services.agent_service.execution.media_execution import MediaExecutionExpired, require_media_execution
from backend.services.extension_service.mcp import call_mcp_tool, get_mcp_tools
from backend.services.extension_service.tools.registry import register
from backend.services.workspace_service.bindings import open_workdir
from backend.services.workspace_service.filesystem import WorkspaceFiles, normalize_workspace_path
from backend.services.workspace_service.paths import workspace_paths
from backend.shared.image_validation import verify_image

_FORMATS = ("JPEG", "PNG", "WEBP", "TIFF")


class ImageMcpInput(BaseModel):
    tool_name: str = Field(description="本轮已挂载且接受 Base64 图像的公共 MCP 工具完整名称")
    files: dict[str, str] = Field(min_length=1, max_length=2, description="图片参数名到 /workspace/ 文件绝对路径的映射")
    arguments: dict = Field(default_factory=dict, description="其余参数，如 model、confidence。不要在这里填写文件和编码")


def _read(context, paths, image_types):
    root, _ = workspace_paths(context.uid, context.thread_id)
    files = open_workdir(context.uid, context.workdir_path) if context.workdir_path is not None else WorkspaceFiles(root)
    encoded = {}
    for key, path in paths.items():
        if not path.startswith("/workspace/") or normalize_workspace_path(path) != path:
            raise ValueError("需要工作区绝对路径")
        data = files.download(path, max_bytes=8 * 1024 * 1024)
        mime_type = image_types[key]
        _, width, height = verify_image(data, mime_type=None if mime_type == "image/*" else mime_type, formats=_FORMATS)
        if width * height > 8_000_000:
            raise ValueError("超过像素限制")
        encoded[key] = base64.b64encode(data).decode("ascii")
    return files, root.parent, encoded


def _unpack(result: CallToolResult):
    if result.isError or not result.content or len(result.content) > 3:
        raise ValueError("MCP 未返回有效结果")
    artifacts = {}
    report = None
    for block in result.content:
        if isinstance(block, TextContent) and report is None and len(block.text) <= 65536:
            try:
                value = json.loads(block.text)
            except ValueError:
                value = block.text
            report = value if isinstance(value, dict) else {"result": value}
        elif isinstance(block, ImageContent) and len(block.data) <= 24 * 1024 * 1024 and len(artifacts) < 2:
            data = base64.b64decode(block.data, validate=True)
            fmt, _, _ = verify_image(data, mime_type=block.mimeType, formats=_FORMATS)
            artifacts[f"image-{len(artifacts) + 1}.{fmt.lower()}"] = data
        else:
            raise ValueError("MCP 只支持一段文本和最多两张单帧图片")
    return report or {}, artifacts


def _publish(files, staging, tool_name, paths, report, artifacts):
    output = f"/workspace/outputs/vision/{uuid4().hex}"
    with TemporaryDirectory(dir=staging, prefix=".vision-") as tmp:
        folder = Path(tmp) / "result"
        folder.mkdir()
        record = {"tool_name": tool_name, "sources": paths, "result": report}
        (folder / "report.json").write_text(json.dumps(record, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        for filename, data in artifacts.items():
            (folder / filename).write_bytes(data)
        files.publish_directory(folder, output)
    preview = json.dumps(report, ensure_ascii=False)
    return {
        "tool_name": tool_name, "report_path": f"{output}/report.json",
        "images": [f"{output}/{name}" for name in artifacts],
        "result": report if len(preview) <= 4000 else preview[:4000], "truncated": len(preview) > 4000,
    }


@register(
    "call_image_mcp", args_schema=ImageMcpInput, category="builtin", display_name="通过 MCP 分析工作区图像",
    tags=["图像", "MCP"],
    description=(
        "把指定工作区图片发给本轮已挂载的公共 MCP 工具。仅支持声明 Base64 图像参数的工具。"
        "例如 files={\"image\":\"/workspace/bus.jpg\"}，模型和阈值放 arguments。"
        "返回摘要、完整报告路径和图片路径。请勿手写 Base64。"
    ),
)
async def call_image_mcp(tool_name: str, files: dict[str, str], runtime: ToolRuntime[BaseContext], arguments: dict | None = None) -> dict | ToolMessage:
    context = runtime.context

    def failure(message, reason, exc=None):
        # 上游异常可能带有完整编码、内部路径或请求头。只记录失败阶段和异常类型。
        logger.warning(
            "agent.image_mcp run_id=%s tool_call_id=%s mcp_tool=%s reason=%s exception=%s",
            log_identifier(context.run_id), log_identifier(runtime.tool_call_id), log_identifier(tool_name),
            reason, log_identifier(type(exc).__name__) if exc is not None else "-",
        )
        return ToolMessage(content=message, tool_call_id=runtime.tool_call_id, status="error")

    arguments = arguments or {}
    tools = await get_mcp_tools(context.mcps)
    target = next((tool for tool in tools if tool.name == tool_name), None)
    if target is None or not isinstance(target.args_schema, dict):
        return failure("当前角色未挂载此公共 MCP 工具。", "unmounted_tool_name")
    schema = target.args_schema.get("properties", {})
    image_types = {
        name: info["contentMediaType"] for name, info in schema.items()
        if isinstance(info, dict) and info.get("contentEncoding") == "base64"
        and str(info.get("contentMediaType", "")).startswith("image/")
    }
    missing = set(target.args_schema.get("required", ())) - files.keys() - arguments.keys()
    non_image_fields = schema.keys() - image_types.keys()
    if missing or not files.keys() <= image_types.keys() or not arguments.keys() <= non_image_fields:
        return failure("请核对 MCP 工具参数，图片字段只能通过 files 传入。", "image_argument_mismatch")
    try:
        execution = await require_media_execution(context)
        workspace, staging, encoded = await asyncio.to_thread(_read, context, files, image_types)
    except MediaExecutionExpired:
        return failure("当前运行或工作区绑定已失效。", "execution_expired")
    except Exception as exc:
        return failure("请在当前 /workspace/ 选择格式匹配且可读取的单帧图片，最大 8 MiB、800 万像素。", "image_read_or_size", exc)

    phase = "mcp_call"
    try:
        await require_media_execution(context, execution)
        result = await call_mcp_tool(tool_name, {**arguments, **encoded})
        phase = "mcp_result"
        report, artifacts = await asyncio.to_thread(_unpack, result)
        await require_media_execution(context, execution)
        phase = "publish"
        return await asyncio.to_thread(_publish, workspace, staging, tool_name, files, report, artifacts)
    except MediaExecutionExpired:
        return failure("执行已失效，未交付图像结果。", "execution_expired")
    except Exception as exc:
        return failure("MCP 调用或结果校验失败，请检查任务参数、图像和服务状态。", phase, exc)
