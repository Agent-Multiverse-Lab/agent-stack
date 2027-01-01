"""用临时目录和本地子进程运行 Cube 适配器生成的命令与传输脚本。"""

import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.sandbox.providers.cube.sandbox_backend import CubeSandboxBackend


@pytest.fixture
def backend(tmp_path):
    def run(command, *, cwd, timeout):
        assert cwd == "/workspace"
        args = shlex.split(command)
        assert args[:3] == ["timeout", "--signal=TERM", "--kill-after=5s"]
        assert timeout == int(args[3].removesuffix("s")) + 10
        result = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=timeout)
        return SimpleNamespace(stdout=result.stdout, stderr=result.stderr, exit_code=result.returncode)

    def write(path, data):
        assert Path(path).parent == tmp_path
        Path(path).write_bytes(data)

    client = SimpleNamespace(
        sandbox_id="local", files=SimpleNamespace(write=write),
        commands=SimpleNamespace(run=run),
    )
    return CubeSandboxBackend(uid="alice", thread_id="thread", client=client)


@pytest.mark.parametrize("content", [b"", bytes(range(256)) * 5000, "中文\n".encode() * 30000], ids=["empty", "binary", "utf8"])
def test_download_returns_complete_bytes_beyond_preview_limit(backend, tmp_path, content):
    path = str(tmp_path / "data.bin")
    assert backend.upload_files([(path, content)])[0].error is None
    result = backend.download_files([path])[0]
    assert result.error is None
    assert result.content == content


def test_missing_and_invalid_files_are_reported_individually(backend, tmp_path):
    results = backend.download_files([str(tmp_path / "missing"), "../escape"])
    assert results[0].error == "file_not_found"
    assert results[1].error == "invalid_path"
    assert all(result.content is None for result in results)


@pytest.mark.skipif(sys.platform != "linux", reason="需要 Linux procfs 的动态文件")
def test_inconsistent_size_never_returns_partial_file(backend):
    # procfs 报告长度为零，但读取会返回真实进程信息。
    result = backend.download_files(["/proc/self/status"])[0]
    assert result.content is None
    assert "Incomplete" in result.error


def test_execute_preserves_exit_code_stderr_and_full_output(backend):
    result = backend.execute("printf '%0200000d' 0; printf failure >&2; exit 7", timeout=2)
    assert result.exit_code == 7
    assert result.output == "0" * 200000 + "\nfailure"
    assert not result.truncated


def test_unreadable_result_does_not_replay_command(backend, tmp_path):
    result = backend.execute(r"printf x >> once; printf '\377'")
    assert result.exit_code == 1
    assert "UnicodeDecodeError" in result.output
    assert (tmp_path / "once").read_bytes() == b"x"
