"""把当前会话工作区内已经生成的结果文件登记为交付物，供前端预览和下载。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from langchain.tools import InjectedToolCallId, ToolRuntime
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from pydantic import BaseModel, Field

from backend.extensions.tools.registry import register
from backend.workspace.bindings import open_workdir, scoped_path
from backend.workspace.filesystem import WorkspaceFiles


class PresentArtifactsInput(BaseModel):
    """声明交付物文件路径。"""

    filepaths: list[str] = Field(description="需要展示给用户的文件绝对路径列表")


PRESENT_ARTIFACTS_DESCRIPTION = """将已经生成好的结果文件展示给用户。

使用场景：
1. 你已经在当前会话项目工作目录中写好了最终结果文件
2. 你希望前端在对话中显示这些结果文件卡片
3. 这些文件需要支持下载或预览

注意事项：
1. 只能传入当前项目目录内的普通文件，推荐放在项目的 outputs/ 下
2. 不要传入目录、符号链接、不存在或工作区之外的文件
3. 不要传入中间过程文件，只有真正需要给用户看的结果文件才调用
4. 可以一次传多个文件，重复路径会自动去重
"""


def normalize_artifact_paths(workspace_root: Path, filepaths: list[str], workdir: str = "") -> list[str]:
    """使用文件面板相同的目录边界和逐层无链接检查。"""
    files = WorkspaceFiles(workspace_root, workdir)
    normalized = []
    for filepath in filepaths:
        path = scoped_path(files, filepath)
        try:
            if not files.is_downloadable(path):
                raise ValueError("交付物必须是可下载的普通文件")
        except OSError as exc:
            raise ValueError("交付物不存在或不可访问") from exc
        normalized.append(path)
    return list(dict.fromkeys(normalized))


@register(
    "present_artifacts",
    description=PRESENT_ARTIFACTS_DESCRIPTION,
    args_schema=PresentArtifactsInput,
    category="builtin",
    tags=["文件"],
    display_name="展示交付物",
)
def present_artifacts(
    filepaths: list[str],
    runtime: ToolRuntime,
    tool_call_id: Annotated[str, InjectedToolCallId],
) -> Command:
    """登记当前用户可见的普通文件，使前端展示给用户。"""
    try:
        context = runtime.context
        files = open_workdir(context.uid, context.workdir_path)
        normalized_paths = normalize_artifact_paths(files.root, filepaths, files.workdir)
    except (ValueError, OSError, TypeError, AttributeError) as exc:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content=f"Error: {exc}",
                        tool_call_id=tool_call_id,
                        status="error",
                    )
                ]
            }
        )

    return Command(
        update={
            "artifacts": normalized_paths,
            "messages": [
                ToolMessage(content="已将交付物展示给用户", tool_call_id=tool_call_id)
            ],
        }
    )
