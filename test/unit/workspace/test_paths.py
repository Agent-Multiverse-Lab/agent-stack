"""工作区虚拟路径可以规范化，持久化的相对目录必须已经是规范形式。"""

import pytest

from backend.configs import config
from backend.services.workspace_service.bindings import relative_path
from backend.services.workspace_service.filesystem import normalize_workspace_path
from backend.services.workspace_service.paths import skill_view_path, workspace_paths


@pytest.mark.parametrize("suffix", ["../private", "out/../in", "a\\b", "文\0件", "out/\nlogs"])
def test_runtime_and_project_paths_reject_the_same_invalid_components(suffix):
    with pytest.raises(ValueError, match="inside /workspace"):
        normalize_workspace_path(f"/workspace/{suffix}")
    with pytest.raises(ValueError):
        relative_path(suffix)


@pytest.mark.parametrize("path", ["workspace/notes", "/workspace-old/notes", "/other/workspace/notes"])
def test_virtual_root_must_be_an_absolute_directory_component(path):
    with pytest.raises(ValueError, match="inside /workspace"):
        normalize_workspace_path(path)


@pytest.mark.parametrize("path", ["项目//报告", "项目/./报告", "项目/报告/"])
def test_only_runtime_paths_allow_redundant_separators_and_dot_components(path):
    assert normalize_workspace_path(f"/workspace/{path}") == "/workspace/项目/报告"
    with pytest.raises(ValueError, match="有效相对路径"):
        relative_path(path)


def test_project_binding_limits_component_bytes_and_total_characters_separately():
    component = "文" * 85
    assert relative_path(component) == component
    with pytest.raises(ValueError, match="有效相对路径"):
        relative_path(component + "1")

    longest = ("a" * 255 + "/") * 3 + "b" * 254 + "/c"
    assert relative_path(longest) == longest
    with pytest.raises(ValueError, match="有效相对路径"):
        relative_path(longest + "d")


def test_skill_view_cannot_be_reused_by_a_different_user(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "save_dir", str(tmp_path))
    view = skill_view_path("alice", "analyst")
    assert workspace_paths("alice", "chat-1", view) == (tmp_path / "workspaces/alice", view)
    with pytest.raises(ValueError, match="Invalid skill root"):
        workspace_paths("bob", "chat-2", view)
    with pytest.raises(ValueError, match="Invalid skill root"):
        workspace_paths("alice", "chat-2", tmp_path / "skills/../private")
    assert list(tmp_path.iterdir()) == []
