"""单个 Run 的技能目录。只从已授权的只读视图加载指令。"""

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal
from uuid import uuid4

from backend.services.extension_service.skills.package import MANIFEST, SLUG, SkillDependencies, SkillPackage

# 显式引用多个大包也不能耗尽上下文。超出预算的包仍提供按需读取入口。
PRELOAD_BYTES = 32 * 1024


@dataclass(frozen=True, slots=True)
class RuntimeSkill:
    slug: str
    description: str
    source_scope: Literal["builtin", "personal", "shared"]
    revision: str | None = None
    content: str | None = None
    version: str | None = None
    content_hash: str | None = None
    dependencies: SkillDependencies = SkillDependencies()


def builtin_skill(directory: Path) -> RuntimeSkill | None:
    """内置来源与安装包共用清单校验。不跟随链接，单个坏包不影响其他技能。"""
    manifest = directory / MANIFEST
    if directory.is_symlink() or manifest.is_symlink() or not SLUG.fullmatch(directory.name):
        return None
    try:
        with manifest.open("rb") as stream:
            package = SkillPackage.upload(MANIFEST, stream.read(256 * 1024 + 1))
    except (OSError, ValueError):
        return None
    if package.slug != directory.name:
        return None
    return RuntimeSkill(package.slug, package.description, "builtin", version=package.version, dependencies=package.dependencies)


def _closure(roots: Iterable[str], catalog: dict[str, RuntimeSkill]) -> list[str]:
    """按声明顺序展开依赖，保留缺失项以便调用方判断依赖是否完整。"""
    pending = list(roots)[::-1]
    seen = {}
    while pending:
        slug = pending.pop()
        if slug in seen:
            continue
        seen[slug] = None
        if slug in catalog:
            pending.extend(reversed(catalog[slug].dependencies.skills))
    return list(seen)


@dataclass(frozen=True, slots=True)
class SkillRuntime:
    root: str
    skills: tuple[RuntimeSkill, ...] = ()
    preloaded: tuple[str, ...] = ()
    gated_tools: frozenset[str] = frozenset()
    gated_mcps: frozenset[str] = frozenset()
    # 同一会话跨 Run 复用检查点，只有这一批授权过的技能可以复用读取结果。
    scope: str = field(default_factory=lambda: uuid4().hex, init=False, compare=False)

    @classmethod
    def prepare(
        cls,
        root: Path,
        available: dict[str, RuntimeSkill],
        selected: list[str] | None,
        preload: list[str] | None,
    ) -> "SkillRuntime":
        """在发布锁内固定清单和正文，前端只能从当前授权结果中选择。"""
        roots = list(available) if selected is None else selected
        selected_skills = {slug: available[slug] for slug in _closure(roots, available) if slug in available}
        requested = set(preload or ())
        preloaded = []
        remaining = PRELOAD_BYTES
        for slug in dict.fromkeys(roots):
            if slug not in requested or slug not in selected_skills:
                continue
            # 依赖不完整或整体超预算时，整组保留为按需读取。
            pending = {}
            budget = remaining
            for name in _closure([slug], selected_skills):
                skill = selected_skills.get(name)
                if skill is None:
                    break
                if skill.content is not None:
                    continue
                with (root / name / MANIFEST).open("rb") as stream:
                    data = stream.read(budget + 1)
                if len(data) > budget:
                    break
                pending[name] = replace(skill, content=data.decode("utf-8-sig"))
                budget -= len(data)
            else:
                selected_skills.update(pending)
                preloaded.append(slug)
                remaining = budget
        return cls(
            str(root), tuple(selected_skills.values()), tuple(preloaded),
            frozenset(name for skill in available.values() for name in skill.dependencies.tools),
            frozenset(name for skill in available.values() for name in skill.dependencies.mcps),
        )

    def snapshot(self) -> list[dict[str, str | None]]:
        """记录准备时实际选中的包和预加载结果，排除正文、描述和宿主路径。"""
        entries = []
        for skill in self.skills:
            entry = {
                "slug": skill.slug,
                "source_scope": skill.source_scope,
                "version": skill.version,
                "revision": skill.revision,
                "content_hash": skill.content_hash,
            }
            if skill.content is not None:
                entry["preload_content_hash"] = hashlib.sha256(skill.content.encode()).hexdigest()
            entries.append(entry)
        return entries

    def current(self) -> tuple[RuntimeSkill, ...]:
        """撤权会移除目录。同名重装的修订不能复用上次授权的正文。"""
        if not self.skills:
            return ()
        root = Path(self.root)
        try:
            revisions = json.loads(root.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        if not isinstance(revisions, dict):
            return ()
        return tuple(
            skill
            for skill in self.skills
            if revisions.get(skill.slug) == (skill.revision or skill.content_hash)
            and (root / skill.slug / MANIFEST).is_file()
        )

    def active(self, state: dict, current: tuple[RuntimeSkill, ...]) -> set[str]:
        """仅激活本次已读取或预加载、且所有依赖当前仍可用的技能。"""
        activation = state.get("activated_skills")
        reads = activation.get("slugs", ()) if isinstance(activation, dict) and activation.get("scope") == self.scope else ()
        catalog = {skill.slug: skill for skill in current}
        active = set()
        for slug in (*self.preloaded, *reads):
            if slug not in active:
                closure = _closure([slug], catalog)
                if all(name in catalog for name in closure):
                    active.update(closure)
        return active

    def tool_filter(self, state: dict) -> Callable[[str, str | None], bool]:
        """在外层已授权的工具中收紧可见范围。撤权、取消选择都不能解除激活要求。"""
        denied_tools, denied_mcps = set(self.gated_tools), set(self.gated_mcps)
        if denied_tools or denied_mcps:
            current = self.current()
            active = self.active(state, current)
            for skill in current:
                if skill.slug in active:
                    denied_tools.difference_update(skill.dependencies.tools)
                    denied_mcps.difference_update(skill.dependencies.mcps)

        def allowed(tool_name: str, mcp_server: str | None) -> bool:
            return mcp_server not in denied_mcps if mcp_server is not None else tool_name not in denied_tools

        return allowed

    def tool_allowed(self, tool_name: str, mcp_server: str | None, state: dict) -> bool:
        return self.tool_filter(state)(tool_name, mcp_server)
