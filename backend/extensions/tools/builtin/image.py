"""由 Leader 在当前会话生成或编辑一张图片，并登记真实文件。"""

import asyncio
import json
from io import BytesIO
from typing import Annotated, Any, Literal
from uuid import uuid4

from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from PIL import Image, ImageOps
from pydantic import Field

from backend.agents.repositories import AgentRunRepository, AgentSessionRepository
from backend.database import session_context
from backend.extensions.tools.builtin.present_artifacts import ARTIFACTS_VIRTUAL_ROOT
from backend.extensions.tools.registry import register
from backend.model.model_provider.image import MAX_IMAGE_BYTES, ImageError, request_image
from backend.utils.image_validation import verify_image
from backend.workspace.bindings import workspace_root_for
from backend.workspace.filesystem import WorkspaceFiles, normalize_workspace_path

Prompt = Annotated[str, Field(min_length=1, max_length=2000, description="生成要求或具体修改指令，不超过 2000 个字符")]
Size = Annotated[Literal["auto", "1024x1024", "1536x1024", "1024x1536"], Field(description="目标宽高，auto 由模型决定")]
_FORMATS = ("PNG", "JPEG", "WEBP")
_GUIDE = "服务端设置 IMAGE_MODEL（内置 DashScope 千问或 OpenAI GPT Image）。在对应官方供应商设置中配置密钥，勾选图片模型后启用并保存。"


@register(
    category="builtin", display_name="生成图片", tags=["图片"], config_guide=_GUIDE,
    description="按用户要求从文字生成一张图片。成功时已将文件交付到 /workspace/outputs，无需再登记。外部计费，请勿自动重试。",
)
async def generate_image(prompt: Prompt, runtime: ToolRuntime[Any], size: Size = "1024x1024") -> Command:
    """以文字生成图片。"""
    return await _deliver(runtime, prompt, size, None)


@register(
    category="builtin", display_name="编辑图片", tags=["图片"], config_guide=_GUIDE,
    description="仅在用户授权编辑指定图片时调用。将工作区内该图的像素发给图片供应商，另存新图并交付，保留原图。外部计费，请勿自动重试。",
)
async def edit_image(
    prompt: Prompt,
    source_path: Annotated[str, Field(min_length=1, max_length=1024, description="已获授权的 /workspace/ 内 PNG、JPEG 或 WebP 单帧图片绝对路径，最多 10 MiB")],
    runtime: ToolRuntime[Any],
    size: Size = "auto",
) -> Command:
    """以单张工作区图片为输入生成编辑结果。"""
    return await _deliver(runtime, prompt, size, source_path)


async def _deliver(runtime: ToolRuntime, prompt: str, size: Size, source_path: str | None) -> Command:
    """仅在文件落盘后发布工具结果，避免将可计费的失败抛入自动重试。"""
    context = runtime.context
    call_id = runtime.tool_call_id
    try:
        if not prompt.strip():
            raise ImageError("请提供图片生成或编辑要求。")
        execution = await _require_execution(context)
        root = await asyncio.to_thread(workspace_root_for, context.uid, context.thread_id, context.workdir_path)
        files = WorkspaceFiles(root)
        await asyncio.to_thread(files.require_directory, ARTIFACTS_VIRTUAL_ROOT)
        source = None if source_path is None else await asyncio.to_thread(_read_source, files, source_path)
        result = await request_image(model_ref=context.image_model, prompt=prompt, size=size, source_png=source)
        try:
            fmt, width, height = await asyncio.to_thread(verify_image, result, formats=_FORMATS)
        except (ValueError, SyntaxError, OSError, Image.DecompressionBombError):
            raise ImageError("供应商返回的图片无法完整解码或超出单帧大小限制。") from None

        if await _require_execution(context) != execution:
            raise ImageError("运行归属已变化，结果未交付。")
        name = f"image-{uuid4().hex}.{fmt.lower()}"
        await asyncio.to_thread(files.upload, ARTIFACTS_VIRTUAL_ROOT, name, result, create_only=True)
    except ImageError as exc:
        error = str(exc)
    except (ValueError, OSError):
        error = "无法访问当前工作目录或写入图片，请检查目录和权限。"
    except Exception:
        # SQL、请求和文件系统异常可能包含密钥、原图或物理路径。取消信号仍向外传播。
        error = "图片工具执行失败，请检查运行状态和供应商配置。"
    else:
        path = f"{ARTIFACTS_VIRTUAL_ROOT}/{name}"
        content = json.dumps({
            "operation": "edit" if source is not None else "generate",
            "path": path, "width": width, "height": height,
        })
        return Command(update={
            "artifacts": [path],
            "messages": [ToolMessage(tool_call_id=call_id, content=content)],
        })
    return Command(update={"messages": [ToolMessage(tool_call_id=call_id, status="error", content=error)]})


async def _require_execution(context) -> str:
    """在外发和交付前检查用户、会话绑定与当前 Run 租约，不跨网络请求持有数据库连接。"""
    denied = "当前会话或运行已不可用，无法生成或编辑图片。"
    async with session_context() as db:
        runs = AgentRunRepository(db)
        run = await runs.get_user_run(run_id=context.run_id, uid=context.uid, thread_id=context.thread_id)
        if not run or run.agent_status != "running" or not run.worker_id:
            raise ImageError(denied)
        session = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(context.thread_id, context.uid)
        if not session or session.id != run.agent_session_id or session.workdir_path != context.workdir_path:
            raise ImageError(denied)
        state = await runs.check_run_stopped(context.run_id, worker_id=run.worker_id)
        if state.stopped or not state.execution_id:
            raise ImageError(denied)
        return state.execution_id


def _read_source(files: WorkspaceFiles, path: str) -> bytes:
    """只转发解码后的像素，排除路径、原文件尾部及 EXIF 等隐私数据。"""
    try:
        if normalize_workspace_path(path) != path:
            raise ValueError
        data = files.download(path, max_bytes=MAX_IMAGE_BYTES)
        verify_image(data, formats=_FORMATS)
        with Image.open(BytesIO(data), formats=_FORMATS) as image:
            pixels = ImageOps.exif_transpose(image).convert("RGBA")
            pixels.info.clear()
            output = BytesIO()
            pixels.save(output, format="PNG")
        if output.tell() > MAX_IMAGE_BYTES:
            raise ValueError
        return output.getvalue()
    except (ValueError, SyntaxError, OSError, Image.DecompressionBombError):
        raise ImageError("请使用当前工作目录内可读取的单帧 PNG、JPEG 或 WebP 文件，原图及转码后均不得超过 10 MiB。") from None
