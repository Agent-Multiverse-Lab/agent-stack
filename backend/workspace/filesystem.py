"""宿主机工作区文件操作。调用方负责验证所属用户及会话。"""

from __future__ import annotations

import errno
import io
import os
import stat
from collections import deque
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import uuid4

WORKSPACE_PATH = "/workspace"
MAX_ARTIFACT_DOWNLOAD_BYTES = 128 * 1024 * 1024
MAX_FILE_PREVIEW_LINES = 2000
MAX_FILE_PREVIEW_CHARS = 200_000
MAX_FOLDER_DEPTH = 64
MAX_DELETE_ENTRIES = 10_000


def normalize_workspace_path(path: str) -> str:
    virtual = PurePosixPath("/" + path.lstrip("/"))
    if not path.startswith("/") or "\\" in path or any(ord(c) < 32 for c in path) or ".." in virtual.parts or not virtual.is_relative_to(WORKSPACE_PATH):
        raise ValueError("path must be inside /workspace")
    return str(virtual)


def _filename(name: str) -> str:
    if not name or name in {".", ".."} or any(char in "/\\" or ord(char) < 32 for char in name):
        raise ValueError("Enter a valid file name without path separators")
    return name


def _regular(parent: int, name: str) -> os.stat_result:
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Choose a regular file")
    return info


@contextmanager
def _reader(parent: int, name: str) -> Generator[BinaryIO]:
    info = _regular(parent, name)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as source:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, info):
            raise ValueError("File changed during access")
        yield source
        after = os.fstat(fd)
        if (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise FileExistsError("File changed during access. Reopen it before saving")


def _read_text(parent: int, name: str, limit: int = MAX_FILE_PREVIEW_CHARS) -> str:
    with _reader(parent, name) as source:
        reader = io.TextIOWrapper(source, encoding="utf-8", newline="")
        try:
            content = reader.read(limit + 1)
        except UnicodeDecodeError as error:
            raise ValueError("file is not UTF-8 text") from error
        finally:
            reader.detach()
        if "\x00" in content:
            raise ValueError("file is not UTF-8 text")
        return content


def _replace(parent: int, name: str, data: bytes, previous: os.stat_result | None) -> None:
    # 临时文件也在已打开的目录下创建。上传和编辑都不跟随目标链接，不原地截断文件。
    temp = f".agent-stack-{uuid4().hex}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 if previous else 0o644, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as dest:
            dest.write(data)
            if previous is not None:
                os.fchmod(fd, previous.st_mode & 0o777)
        if previous is not None:
            current = _regular(parent, name)
            if not os.path.samestat(current, previous) or current.st_ctime_ns != previous.st_ctime_ns:
                raise FileExistsError("File changed. Reopen it before saving")
        os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        try:
            os.unlink(temp, dir_fd=parent)
        except FileNotFoundError:
            pass


def _delete_tree(parent: int, name: str) -> None:
    # 先限定删除范围，超出预算时不动任何条目。第二遍只删除预检记录的目录项。
    plan: dict[tuple[int, int], list[tuple[str, os.stat_result]]] = {}
    remaining = MAX_DELETE_ENTRIES

    def visit(parent: int, name: str, expected: os.stat_result, depth: int, *, remove: bool) -> None:
        nonlocal remaining
        if depth > MAX_FOLDER_DEPTH:
            raise ValueError("Folder is too deep to delete")
        directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if not os.path.samestat(expected, os.fstat(directory)):
                raise FileExistsError("Folder changed during deletion")
            key = (expected.st_dev, expected.st_ino)
            if not remove:
                plan[key] = []
                with os.scandir(directory) as entries:
                    for entry in entries:
                        remaining -= 1
                        if remaining < 0:
                            raise ValueError("Too many entries to delete at once")
                        plan[key].append((entry.name, entry.stat(follow_symlinks=False)))
            for child, info in plan[key]:
                if stat.S_ISDIR(info.st_mode):
                    visit(directory, child, info, depth + 1, remove=remove)
                elif remove:
                    # 目录内的符号链接只移除链接本身。
                    if not os.path.samestat(info, os.stat(child, dir_fd=directory, follow_symlinks=False)):
                        raise FileExistsError("File changed during deletion")
                    os.unlink(child, dir_fd=directory)
        finally:
            os.close(directory)
        if remove:
            if not os.path.samestat(expected, os.stat(name, dir_fd=parent, follow_symlinks=False)):
                raise FileExistsError("Folder changed during deletion")
            os.rmdir(name, dir_fd=parent)

    root = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(root.st_mode):
        raise ValueError("Choose a directory without symbolic links")
    try:
        visit(parent, name, root, 1, remove=False)
        visit(parent, name, root, 1, remove=True)
    except OSError as exc:
        if exc.errno in {errno.ENOENT, errno.ENOTEMPTY, errno.ENOTDIR, errno.ELOOP, errno.EISDIR}:
            raise FileExistsError("Folder changed during deletion") from exc
        raise


@dataclass(frozen=True)
class WorkspaceFiles:
    root: Path

    def require_directory(self, path: str) -> None:
        with self._directory(path):
            pass

    def mkdir(self, path: str, *, parents: bool = False) -> None:
        with self._file(path, parents=parents) as (parent, name):
            os.mkdir(name, dir_fd=parent)

    def publish_directory(self, source: Path, target: str) -> None:
        """将同卷私有暂存目录整体移入工作区，目标父目录沿用无链接边界。"""
        with self._file(target, parents=True) as (parent, name):
            if not stat.S_ISDIR(source.lstat().st_mode):
                raise ValueError("Expected a staged directory")
            os.rename(source, name, dst_dir_fd=parent)

    def ensure_directory(self, path: str) -> None:
        with self._directory(path, create=True):
            pass

    @contextmanager
    def _directory(self, path: str, *, create: bool = False, subdirs: tuple[str, ...] = ()) -> Generator[int]:
        """逐层打开目录，后续操作只使用相对目录描述符，避免校验后被替换成链接。"""
        if os.name != "posix":
            raise RuntimeError("Workspace access requires Linux or WSL")
        relative = PurePosixPath(normalize_workspace_path(path)).relative_to(WORKSPACE_PATH)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        # O_NOFOLLOW 只保护最后一段，用户目录的每个祖先也必须逐层打开。
        root = self.root.absolute()
        parts = root.parts[1:]
        # 上级目录可以只允许穿过，只有工作区本身需要可枚举的描述符。
        search_flags = flags | getattr(os, "O_PATH", 0)
        directory = os.open(root.anchor, search_flags if parts else flags)
        try:
            for depth, component in enumerate(parts, start=1):
                child = os.open(component, flags if depth == len(parts) else search_flags, dir_fd=directory)
                os.close(directory)
                directory = child
            # 文件夹上传只允许补齐相对路径，用户选择的目标目录必须已经存在。
            for index, part in enumerate((*relative.parts, *subdirs)):
                if create or index >= len(relative.parts):
                    _filename(part)
                    try:
                        os.mkdir(part, dir_fd=directory)
                    except FileExistsError:
                        pass
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
            yield directory
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise ValueError("Choose a directory without symbolic links") from error
            raise
        finally:
            os.close(directory)

    @contextmanager
    def _file(self, path: str, *, parents: bool = False) -> Generator[tuple[int, str]]:
        virtual = PurePosixPath(normalize_workspace_path(path))
        if str(virtual) == WORKSPACE_PATH:
            raise ValueError("path must point to a file inside /workspace")
        with self._directory(str(virtual.parent), create=parents) as parent:
            yield parent, virtual.name

    def list_dir(self, path: str) -> list[tuple[str, os.stat_result]]:
        entries = []
        with self._directory(path) as parent:
            for name in os.listdir(parent):
                try:
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
                    entries.append((name, info))
        return entries

    def walk_visible(self, *, exclude_dirs: frozenset[str], max_entries: int, max_depth: int) -> Iterator[tuple[str, str, bool]]:
        """按层枚举虚拟路径。预算包含跳过的条目，避免一个大目录耗尽搜索资源。"""
        pending = deque([(WORKSPACE_PATH, 1)])
        while pending and max_entries > 0:
            directory, depth = pending.popleft()
            try:
                with self._directory(directory) as parent, os.scandir(parent) as entries:
                    for entry in entries:
                        max_entries -= 1
                        if max_entries < 0:
                            return
                        name = entry.name
                        if name.startswith(".") or not name.isprintable():
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                        if is_dir and name in exclude_dirs:
                            continue
                        if not is_dir and not entry.is_file(follow_symlinks=False):
                            continue
                        path = f"{directory}/{name}"
                        if len(path) > 4096:
                            continue
                        if is_dir and depth < max_depth:
                            pending.append((path, depth + 1))
                        yield name, path, is_dir
            except (FileNotFoundError, PermissionError, ValueError):
                # 子目录在两次扫描之间可能已删除、换成链接或不可读。
                if directory == WORKSPACE_PATH:
                    raise

    def is_file(self, path: str) -> bool:
        if normalize_workspace_path(path) == WORKSPACE_PATH:
            return False
        with self._file(path) as (parent, name):
            return stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)

    def is_downloadable(self, path: str) -> bool:
        if normalize_workspace_path(path) == WORKSPACE_PATH:
            return False
        with self._file(path) as (parent, name):
            with _reader(parent, name) as source:
                return os.fstat(source.fileno()).st_size <= MAX_ARTIFACT_DOWNLOAD_BYTES

    def read_text(self, path: str) -> str:
        with self._file(path) as (parent, name):
            return _read_text(parent, name)

    def download(self, path: str, *, max_bytes: int | None = None) -> bytes:
        limit = MAX_ARTIFACT_DOWNLOAD_BYTES if max_bytes is None else min(max_bytes, MAX_ARTIFACT_DOWNLOAD_BYTES)
        with self._file(path) as (parent, name), _reader(parent, name) as source:
            if os.fstat(source.fileno()).st_size > limit:
                raise ValueError("file is too large to download")
            data = source.read(limit + 1)
            if len(data) > limit:
                raise ValueError("file is too large to download")
            return data

    def upload(
        self,
        directory: str,
        filename: str,
        content: bytes,
        *,
        parents: bool = False,
        create_only: bool = False,
        subdirs: tuple[str, ...] = (),
    ) -> None:
        name = _filename(filename)
        if len(content) > MAX_ARTIFACT_DOWNLOAD_BYTES:
            raise ValueError("File exceeds maximum upload size")
        with self._directory(directory, create=parents, subdirs=subdirs) as parent:
            if create_only:
                # 在打开时原子判定目标是否存在。
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=parent)
                with os.fdopen(fd, "wb") as dest:
                    dest.write(content)
                return
            try:
                previous = _regular(parent, name)
            except FileNotFoundError:
                previous = None
            _replace(parent, name, content, previous)

    def save(self, path: str, content: str, previous_content: str, *, limit: int = MAX_FILE_PREVIEW_CHARS) -> None:
        if "\x00" in content or max(len(content), len(previous_content)) > limit:
            raise ValueError("Only complete UTF-8 text files can be edited")
        with self._file(path) as (parent, name):
            previous = _regular(parent, name)
            original = _read_text(parent, name, limit)
            if len(original) > limit:
                raise ValueError("Only complete UTF-8 text files can be edited")
            if original != previous_content:
                raise FileExistsError("File changed. Reopen it before saving")
            if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
                content = content.replace("\r\n", "\n").replace("\n", "\r\n")
            data = content.encode("utf-8")
            if len(data) > MAX_ARTIFACT_DOWNLOAD_BYTES:
                raise ValueError("File exceeds maximum upload size")
            _replace(parent, name, data, previous)

    def rename(self, path: str, target: str) -> str:
        _filename(target)
        with self._file(path) as (parent, name):
            _regular(parent, name)
            # 保留原来的同目录、不覆盖目标文件语义。
            os.link(name, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            os.unlink(name, dir_fd=parent)
        return str(PurePosixPath(path).with_name(target))

    def delete(self, path: str) -> None:
        with self._file(path) as (parent, name):
            _regular(parent, name)
            os.unlink(name, dir_fd=parent)

    def delete_directory(self, path: str) -> None:
        with self._file(path) as (parent, name):
            _delete_tree(parent, name)
