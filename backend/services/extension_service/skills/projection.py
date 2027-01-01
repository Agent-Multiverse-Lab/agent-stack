"""只读 /skill 的宿主副本。挂载根目录保持不变，按完整包替换子目录。"""

import asyncio
import hashlib
import json
import shutil
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend.configs import config
from backend.services.extension_service.skills.package import MANIFEST, SLUG, SkillPackage
from backend.services.extension_service.skills.runtime import RuntimeSkill, SkillRuntime, builtin_skill
from backend.services.workspace_service.filesystem import WORKSPACE_PATH, WorkspaceFiles, normalize_workspace_path
from backend.services.workspace_service.paths import is_skill_view, skill_view_path, validate_identity, workspace_paths


async def finish_io[T](operation: Callable[..., T], *args) -> T:
    """取消时等待写线程结束，再归还数据库行锁。"""
    task = asyncio.create_task(asyncio.to_thread(operation, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


@contextmanager
def _locked(root: Path):
    import fcntl

    root.mkdir(parents=True, exist_ok=True)
    with root.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def download_skill_file(uid: str, thread_id: str, runtime: SkillRuntime | None, path: str, *, max_bytes: int) -> bytes:
    """在发布锁内核对本次选择与修订，避免校验后读到同名新版本。"""
    if runtime is None or not path.startswith("/skill/"):
        raise PermissionError
    _, root = workspace_paths(uid, thread_id, runtime.root)
    virtual = normalize_workspace_path(f"{WORKSPACE_PATH}/{path.removeprefix('/skill/')}")
    parts = PurePosixPath(virtual).relative_to(WORKSPACE_PATH).parts
    if len(parts) < 2 or not is_skill_view(root, uid) or not root.is_dir():
        raise PermissionError
    with _locked(root):
        if not any(skill.slug == parts[0] for skill in runtime.current()):
            raise PermissionError
        return WorkspaceFiles(root).download(virtual, max_bytes=max_bytes)


def builtin_catalog(uid: str, builtin_root: str | Path | None) -> dict[str, RuntimeSkill]:
    _, source = workspace_paths(uid, "catalog", builtin_root)
    if is_skill_view(source, uid):
        raise ValueError("不能将 Skill 投影作为内置源")
    if not source.is_dir():
        return {}
    return {
        directory.name: skill
        for directory in sorted(source.iterdir())
        if (directory / MANIFEST).is_file() and (skill := builtin_skill(directory)) is not None
    }


def _copy_builtin(source: Path, target: Path) -> RuntimeSkill:
    # 内置目录由部署者提供；跳过链接，避免将源目录之外的内容放入投影。
    shutil.copytree(
        source, target, ignore=lambda parent, names: [name for name in names if (Path(parent) / name).is_symlink()]
    )
    # 以发布副本为准，脚本或附件单独更新也会改变包摘要。
    skill = builtin_skill(target)
    if skill is None:
        raise ValueError("发布期间内置 Skill 清单已变化")
    digest = hashlib.sha256()
    files = sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file())
    for name in files:
        with (target / name).open("rb") as stream:
            digest.update(name.encode() + b"\0" + hashlib.file_digest(stream, "sha256").digest())
    return replace(skill, content_hash=digest.hexdigest())


def cached_revisions(uid: str, thread_id: str, agent_slug: str) -> dict[str, str]:
    _, root = workspace_paths(uid, thread_id, skill_view_path(uid, agent_slug))
    index = root.with_suffix(".json")
    if not index.is_file():
        return {}
    return {name: rev for name, rev in json.loads(index.read_text()).items() if (root / name / MANIFEST).is_file()}


def publish(
    uid: str,
    thread_id: str,
    agent_slug: str,
    builtin_root: str | Path | None,
    versions: dict[str, RuntimeSkill],
    packages: dict[str, tuple[str, dict[str, str]]],
    selected: list[str] | None,
    preload: list[str] | None,
) -> SkillRuntime:
    _, source = workspace_paths(uid, thread_id, builtin_root)
    _, root = workspace_paths(uid, thread_id, skill_view_path(uid, agent_slug))
    builtins = builtin_catalog(uid, source)
    managed = {name: info for name, info in versions.items() if name not in builtins}
    index = root.with_suffix(".json")
    with _locked(root), TemporaryDirectory(dir=root.parent) as tmp:
        previous = json.loads(index.read_text()) if index.exists() else {}
        revisions = {}
        for name in [*builtins, *managed]:
            target = root / name
            staged = Path(tmp) / name
            if name in builtins:
                skill = _copy_builtin(source / name, staged)
                builtins[name] = skill
                revisions[name] = skill.content_hash
            else:
                skill = managed[name]
                revision = skill.revision
                revisions[name] = revision
                if previous.get(name) == revision and (target / MANIFEST).is_file():
                    package = SkillPackage.upload(MANIFEST, (target / MANIFEST).read_bytes())
                    managed[name] = replace(skill, dependencies=package.dependencies)
                    continue
                package = SkillPackage.parse(*packages[name])
                if name != package.slug or skill.content_hash != package.content_hash:
                    raise ValueError("Skill 文件摘要或名称不一致")
                managed[name] = replace(skill, dependencies=package.dependencies)
                for path, data in package.files().items():
                    file = staged / path
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(data)
            if target.exists():
                target.rename(Path(tmp) / uuid4().hex)
            staged.rename(target)
        for stale in root.iterdir():
            if stale.name not in managed and stale.name not in builtins:
                stale.rename(Path(tmp) / uuid4().hex)
        pending = Path(tmp) / "index.json"
        pending.write_text(json.dumps(revisions))
        pending.replace(index)
        available = {**builtins, **managed}
        return SkillRuntime.prepare(root, available, selected, preload)


def invalidate(slug: str, owner: str | None, retained_agents: set[str], allowed_uids: list[str] | None) -> None:
    """调用者持有 Skill 写锁。在提交前撤下旧副本，避免删到同名重装的新版本。"""
    if not SLUG.fullmatch(slug):
        raise ValueError("无效的 Skill 名称")
    views = Path(config.save_dir).resolve() / "skill-views"
    if views.is_symlink():
        raise ValueError("无效的 Skill 投影目录")
    if not views.exists():
        return
    if owner:
        validate_identity(owner, "view")
    users = [views / owner] if owner else views.iterdir()
    for user in users:
        if user.is_symlink() or not user.is_dir():
            continue
        retained = set()
        if allowed_uids is None or user.name in allowed_uids:
            retained = {skill_view_path(user.name, agent) for agent in retained_agents}
        for root in user.iterdir():
            if root in retained:
                continue
            if not is_skill_view(root, user.name) or root.is_symlink() or not root.is_dir():
                continue
            with _locked(root):
                target = root / slug
                # 进程可能在目录发布后、索引替换前退出，撤权必须以实际目录为准。
                if target.exists():
                    with TemporaryDirectory(dir=user) as tmp:
                        target.rename(Path(tmp) / "old")
