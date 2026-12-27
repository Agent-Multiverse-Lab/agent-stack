"""Skill 版本的只读摘要、完整性校验与文本比较。"""

from datetime import datetime
from difflib import unified_diff
from itertools import islice
from typing import Literal

from pydantic import BaseModel

from backend.services.extension_service.skills.package import MANIFEST, SkillPackage

MAX_VERSIONS = 50
# 限制 SequenceMatcher 的最坏输入和单次响应大小，仍列出全部发生变化的路径。
MAX_TEXT_BYTES = 64 * 1024
MAX_DIFF_BYTES = 256 * 1024
MAX_LINE_PAIRS = 4_000_000
MAX_DIFF_LINES = 4000


class SkillVersionSummary(BaseModel):
    version: str
    created_at: datetime
    content_hash: str


class SkillHistory(BaseModel):
    revision: str
    versions: list[SkillVersionSummary]


class SkillFileChange(BaseModel):
    path: str
    status: Literal["added", "removed", "modified"]
    diff: str | None = None
    binary: bool = False
    truncated: bool = False


class SkillComparison(BaseModel):
    files: list[SkillFileChange]


def checked_package(slug: str, instruction: str, assets: dict[str, str], digest: str | None) -> SkillPackage:
    """旧安装可能没有摘要。历史行的摘要由表约束保证非空。"""
    if not isinstance(assets, dict) or not all(isinstance(v, str) for v in assets.values()):
        raise ValueError("Skill 附件已损坏")
    package = SkillPackage.parse(instruction, assets)
    if package.slug != slug or (digest is not None and package.content_hash != digest):
        raise ValueError("Skill 名称或内容摘要不匹配")
    return package


def _diff_lines(before: list[str], after: list[str]) -> str:
    lines = islice(unified_diff(before, after), 2, None)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def compare_packages(source: SkillPackage, target: SkillPackage) -> SkillComparison:
    old, new = source.files(), target.files()
    changes = []
    remaining = MAX_DIFF_BYTES
    lines = MAX_DIFF_LINES
    pairs = MAX_LINE_PAIRS
    for path in sorted(old.keys() | new.keys(), key=lambda name: (name != MANIFEST, name)):
        if old.get(path) == new.get(path):
            continue
        change = SkillFileChange(
            path=path, status="added" if path not in old else "removed" if path not in new else "modified"
        )
        changes.append(change)
        left, right = old.get(path, b""), new.get(path, b"")
        if b"\0" in left or b"\0" in right:
            change.binary = True
            continue
        if max(len(left), len(right)) > MAX_TEXT_BYTES:
            change.truncated = True
            continue
        try:
            before = left.decode().splitlines(keepends=True)
            after = right.decode().splitlines(keepends=True)
        except UnicodeDecodeError:
            change.binary = True
            continue
        cost = len(before) * len(after)
        if cost > pairs or not remaining or max(len(before), len(after)) > MAX_DIFF_LINES:
            change.truncated = True
            continue
        pairs -= cost
        diff = _diff_lines(before, after)
        size = len(diff.encode())
        count = diff.count("\n")
        if size > remaining or count > lines:
            change.truncated = True
            continue
        change.diff = diff
        remaining -= size
        lines -= count
    return SkillComparison(files=changes)
