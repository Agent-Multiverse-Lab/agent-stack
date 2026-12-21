"""将 Deep Agents 的文件协议映射到与文件面板共用的工作区操作。"""

import base64
import stat
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import PurePosixPath
from time import monotonic

from deepagents.backends.protocol import (
    DEFAULT_GREP_TIMEOUT,
    FILE_NOT_FOUND,
    INVALID_PATH,
    PERMISSION_DENIED,
    BackendProtocol,
    EditResult,
    FileDownloadResponse,
    FileInfo,
    FileUploadResponse,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import _get_file_type, check_empty_content, perform_string_replacement, slice_read_response

from backend.workspace.bindings import scoped_path
from backend.workspace.filesystem import MAX_ARTIFACT_DOWNLOAD_BYTES, WORKSPACE_PATH, WorkspaceFiles, normalize_workspace_path

_FILE_ERRORS = (OSError, ValueError, RuntimeError)
_GREP_BYTES = 10 * 1024 * 1024


def _path(path: str) -> str:
    # CompositeBackend 已去掉工作区前缀。这里只生成虚拟路径，不拼接宿主路径。
    return normalize_workspace_path(f"{WORKSPACE_PATH}/{path.lstrip('/')}")


def _error(exc: Exception) -> str:
    if isinstance(exc, FileNotFoundError):
        return FILE_NOT_FOUND
    if isinstance(exc, TimeoutError):
        return "Workspace search timed out"
    if isinstance(exc, FileExistsError):
        return "File exists or changed. Read it before editing."
    if isinstance(exc, UnicodeError):
        return "Expected UTF-8 text"
    if isinstance(exc, ValueError):
        return INVALID_PATH
    return PERMISSION_DENIED


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class WorkspaceBackend(BackendProtocol):
    """所有文件操作都在已打开的用户目录下完成，包括递归搜索。"""

    def __init__(self, files: WorkspaceFiles):
        self.files = files

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        try:
            data = self.files.download(_path(file_path))
            if _get_file_type(file_path) != "text":
                return ReadResult(file_data={"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})
            text = data.decode("utf-8")
            part = slice_read_response({"content": text, "encoding": "utf-8"}, offset, limit)
            if isinstance(part, ReadResult):
                return part
            return ReadResult(file_data={"content": check_empty_content(text) or part, "encoding": "utf-8"})
        except _FILE_ERRORS as exc:
            return ReadResult(error=_error(exc))

    def _put(self, path: str, content: bytes, *, create_only: bool) -> None:
        target = PurePosixPath(scoped_path(self.files, _path(path)))
        self.files.upload(str(target.parent), target.name, content, parents=True, create_only=create_only)

    def write(self, file_path: str, content: str) -> WriteResult:
        try:
            self._put(file_path, content.encode("utf-8"), create_only=True)
            return WriteResult(path=file_path)
        except _FILE_ERRORS as exc:
            return WriteResult(error=_error(exc))

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        try:
            path = scoped_path(self.files, _path(file_path))
            original = self.files.download(path).decode("utf-8")
            result = perform_string_replacement(_lf(original), _lf(old_string), _lf(new_string), replace_all)
            if isinstance(result, str):
                return EditResult(error=result)
            updated, count = result
            self.files.save(path, updated, original, limit=MAX_ARTIFACT_DOWNLOAD_BYTES)
            return EditResult(path=file_path, occurrences=count)
        except _FILE_ERRORS as exc:
            return EditResult(error=_error(exc))

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        results = []
        for path, content in files:
            try:
                self._put(path, content, create_only=False)
                results.append(FileUploadResponse(path=path))
            except _FILE_ERRORS as exc:
                results.append(FileUploadResponse(path=path, error=_error(exc)))
        return results

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        results = []
        for path in paths:
            try:
                results.append(FileDownloadResponse(path=path, content=self.files.download(_path(path))))
            except _FILE_ERRORS as exc:
                results.append(FileDownloadResponse(path=path, error=_error(exc)))
        return results

    def _entries(self, path: str) -> Iterator[FileInfo]:
        for name, info in self.files.list_dir(_path(path)):
            is_dir = stat.S_ISDIR(info.st_mode)
            yield FileInfo(
                path=f"{path.rstrip('/')}/{name}" + ("/" if is_dir else ""),
                is_dir=is_dir,
                size=0 if is_dir else info.st_size,
                modified_at=datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
            )

    def ls(self, path: str) -> LsResult:
        try:
            return LsResult(entries=sorted(self._entries(path), key=lambda entry: entry["path"]))
        except _FILE_ERRORS as exc:
            return LsResult(error=_error(exc))

    def _walk(self, path: str, pattern: str) -> Iterator[FileInfo]:
        deadline = monotonic() + DEFAULT_GREP_TIMEOUT
        pending = [path]
        while pending:
            for entry in self._entries(pending.pop()):
                if monotonic() > deadline:
                    raise TimeoutError("Workspace search timed out")
                if entry["is_dir"]:
                    pending.append(entry["path"])
                elif PurePosixPath(entry["path"]).relative_to(path).full_match("**/" + pattern.lstrip("/")):
                    yield entry

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        try:
            return GlobResult(matches=sorted(self._walk(path or "/", pattern), key=lambda entry: entry["path"]))
        except _FILE_ERRORS as exc:
            return GlobResult(error=_error(exc))

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None) -> GrepResult:
        matches = []
        try:
            if path and self.files.is_file(_path(path)):
                paths = [path] if not glob or PurePosixPath(path).full_match("**/" + glob.lstrip("/")) else []
            else:
                paths = (entry["path"] for entry in self._walk(path or "/", glob or "*") if entry["size"] <= _GREP_BYTES)
            for candidate in paths:
                try:
                    data = self.files.download(_path(candidate), max_bytes=_GREP_BYTES)
                    if b"\x00" in data:
                        continue
                    lines = data.decode("utf-8").splitlines()
                except (OSError, ValueError):
                    continue
                for number, line in enumerate(lines, 1):
                    if pattern in line:
                        matches.append(GrepMatch(path=candidate, line=number, text=line))
            return GrepResult(matches=matches)
        except _FILE_ERRORS as exc:
            return GrepResult(error=_error(exc))
