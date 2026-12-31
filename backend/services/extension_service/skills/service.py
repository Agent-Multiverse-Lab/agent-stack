"""Skill 安装、授权、修订校验及 Run 解析。"""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database.models import Agent, Skill, SkillInstallDraft, SkillVersion, User
from backend.services.extension_service.skills import projection as skill_projection
from backend.services.extension_service.skills.package import MAX_BYTES, SkillPackage
from backend.services.extension_service.skills.repository import SkillRepository
from backend.services.extension_service.skills.runtime import RuntimeSkill, SkillRuntime
from backend.services.extension_service.skills.versions import (
    MAX_VERSIONS,
    SkillComparison,
    SkillHistory,
    SkillVersionSummary,
    checked_package,
    compare_packages,
)
from backend.services.identity_service.auth import is_admin_user

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
AgentSlugs = Annotated[list[Identifier], Field(max_length=128)]
UserIds = Annotated[list[Identifier], Field(max_length=512)]


class SkillInstall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_slugs: AgentSlugs
    allowed_uids: UserIds | None = None
    enabled: StrictBool = True


class SkillPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: str = Field(min_length=1, max_length=32)
    enabled: StrictBool | None = None
    agent_slugs: AgentSlugs | None = None
    allowed_uids: UserIds | None = None
    content: str | None = Field(default=None, max_length=262144)
    files: dict[str, str | None] | None = Field(default=None, max_length=128)


class BuiltinSkillSummary(BaseModel):
    slug: str
    name: str
    description: str
    source_type: Literal["builtin"] = "builtin"


class SkillSummary(BaseModel):
    slug: str
    name: str
    description: str
    visibility: Literal["private", "shared"]
    source_type: str
    enabled: bool
    version: str | None
    content_hash: str | None
    revision: str
    agent_slugs: list[str]
    can_manage: bool
    updated_at: datetime


class SkillDetail(SkillSummary):
    content: str
    files: list[str]
    allowed_uids: list[str] | None = None


class SkillDraft(BaseModel):
    id: str
    slug: str
    description: str
    version: str | None
    content_hash: str
    content: str
    files: list[str]
    expires_at: datetime


class SkillConflict(Exception):
    """已有同名安装或持有的修订已失效。"""


class ExpiredDraft(Exception):
    """安装草稿已超过有效期。"""


def _can_read(skill: Skill, uid: str) -> bool:
    if skill.visibility == "private":
        return uid == skill.uid
    allowed = skill.share_config.get("allowed_uids")
    return skill.visibility == "shared" and (allowed is None or uid in allowed)


def _can_manage(skill: Skill, user: User) -> bool:
    if skill.visibility == "private":
        return skill.uid == str(user.uid)
    return skill.visibility == "shared" and is_admin_user(user)


def _summary(skill: Skill, user: User) -> SkillSummary:
    return SkillSummary(
        slug=skill.slug,
        name=skill.name,
        description=skill.description,
        visibility=skill.visibility,
        source_type=skill.source_type,
        enabled=skill.enabled,
        version=skill.version,
        content_hash=skill.content_hash,
        revision=skill.revision,
        updated_at=skill.updated_at,
        agent_slugs=[str(a.slug) for a in skill.agents],
        can_manage=_can_manage(skill, user),
    )


def _detail(skill: Skill, user: User) -> SkillDetail:
    summary = _summary(skill, user)
    return SkillDetail(
        **summary.model_dump(),
        content=skill.instruction,
        files=sorted(skill.skill_assets),
        allowed_uids=skill.share_config.get("allowed_uids") if summary.can_manage else None,
    )


def _version_summary(snapshot: SkillVersion) -> SkillVersionSummary:
    created = snapshot.created_at
    return SkillVersionSummary(
        version=snapshot.version,
        created_at=created if created.tzinfo else created.replace(tzinfo=UTC),
        content_hash=snapshot.content_hash,
    )


def _set_package(skill: Skill, package: SkillPackage) -> None:
    if skill.slug != package.slug:
        raise ValueError("已安装 Skill 的 name 不能修改")
    skill.name = package.slug
    skill.description = package.description
    skill.instruction = package.content
    skill.skill_assets = package.assets
    skill.version = package.version
    skill.content_hash = package.content_hash


def _set_sharing(skill: Skill, allowed: list[str] | None) -> None:
    if allowed is not None and skill.visibility != "shared":
        raise ValueError("个人 Skill 不支持授权")
    skill.share_config = {"allowed_uids": sorted(set(allowed))} if allowed is not None else {}


class SkillService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = SkillRepository(db)

    async def list_skills(
        self, user: User, *, accessible: bool = False, agent_slug: str | None = None
    ) -> list[SkillSummary]:
        rows = await self.repo.list_for_user(str(user.uid), agent_slug=agent_slug)
        return [
            _summary(row, user)
            for row in rows
            if (row.enabled and _can_read(row, str(user.uid))) or (not accessible and _can_manage(row, user))
        ]

    async def list_agent_skills(self, user: User, agent: Agent) -> list[BuiltinSkillSummary | SkillSummary]:
        """与运行时使用相同的内置根和同名优先级。"""
        builtins = await asyncio.to_thread(
            skill_projection.builtin_catalog, str(user.uid), (agent.agent_config or {}).get("skill_root")
        )
        installed = await self.list_skills(user, accessible=True, agent_slug=str(agent.slug))
        return [
            *(BuiltinSkillSummary(slug=s.slug, name=s.slug, description=s.description) for s in builtins.values()),
            *(s for s in installed if s.slug not in builtins),
        ]

    async def prepare(self, user: User, filename: str, data: bytes) -> SkillDraft:
        package = await asyncio.to_thread(SkillPackage.upload, filename, data)
        result = await self.stage_draft(user, package)
        await self.db.commit()
        return result

    async def stage_draft(self, user: User, package: SkillPackage) -> SkillDraft:
        """由调用方将草稿与同一事务的工具回执一起提交。"""
        now = datetime.now(UTC)
        await self.repo.expire_drafts(now)
        draft = SkillInstallDraft(
            uid=str(user.uid),
            instruction=package.content,
            skill_assets=package.assets,
            expires_at=now + timedelta(hours=1),
        )
        self.db.add(draft)
        await self.db.flush()
        return SkillDraft(
            id=draft.id,
            slug=package.slug,
            description=package.description,
            version=package.version,
            content_hash=package.content_hash,
            content=package.content,
            files=sorted(package.assets),
            expires_at=draft.expires_at,
        )

    async def install(self, user: User, draft_id: str, options: SkillInstall, *, shared: bool) -> SkillDetail:
        if shared and not is_admin_user(user):
            raise PermissionError("只有管理员可以安装共享 Skill")
        draft = await self.repo.draft(str(user.uid), draft_id)
        if draft is None:
            raise LookupError("安装草稿不存在")
        if draft.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
            raise ExpiredDraft("安装草稿已过期，请重新上传")
        package = await asyncio.to_thread(SkillPackage.parse, draft.instruction, draft.skill_assets)
        if (Path(config.save_dir) / "skills" / package.slug / "SKILL.md").exists():
            raise SkillConflict("与内置 Skill 同名")
        skill = Skill(
            slug=package.slug,
            uid=str(user.uid),
            visibility="shared" if shared else "private",
            created_by=str(user.uid),
            updated_by=str(user.uid),
            enabled=options.enabled,
            agents=await self.repo.agents(options.agent_slugs),
        )
        _set_package(skill, package)
        _set_sharing(skill, options.allowed_uids)
        self.db.add(skill)
        await self.db.delete(draft)
        try:
            await self.db.flush()
            result = _detail(skill, user)
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            if getattr(exc.orig, "sqlstate", None) != "23505" and "UNIQUE constraint failed: skill.slug" not in str(
                exc.orig
            ):
                raise
            raise SkillConflict("Skill 名称已被使用，请修改 name 后重新上传") from exc
        return result

    async def _get(
        self, user: User, slug: str, *, expected_revision: str | None = None,
        management_read: bool = False, metadata_only: bool = False,
    ) -> Skill:
        write = expected_revision is not None and not management_read
        row = await self.repo.get(slug, write=write, metadata_only=metadata_only)
        if not row or not (_can_manage(row, user) or (row.enabled and _can_read(row, str(user.uid)))):
            raise LookupError("Skill 不存在")
        if write or management_read:
            if not _can_manage(row, user) or row.source_type == "builtin":
                raise PermissionError("无权修改此 Skill")
            if expected_revision is not None and row.revision != expected_revision:
                raise SkillConflict("Skill 已变化，请重新加载后再操作")
        return row

    async def detail(self, user: User, slug: str) -> SkillDetail:
        return _detail(await self._get(user, slug), user)

    async def package(self, user: User, slug: str) -> SkillPackage:
        row = await self._get(user, slug)
        return await asyncio.to_thread(SkillPackage.parse, row.instruction, row.skill_assets)

    async def list_versions(self, user: User, slug: str) -> SkillHistory:
        row = await self._get(user, slug, management_read=True, metadata_only=True)
        versions = await self.repo.versions(row.id)
        return SkillHistory(revision=row.revision, versions=[_version_summary(v) for v in versions])

    async def release_version(self, user: User, slug: str, expected_revision: str) -> SkillVersionSummary:
        row = await self._get(user, slug, expected_revision=expected_revision)
        package = await asyncio.to_thread(checked_package, slug, row.instruction, row.skill_assets, row.content_hash)
        versions = await self.repo.versions(row.id)
        if any(v.content_hash == package.content_hash for v in versions):
            raise SkillConflict("当前内容已有历史版本")
        if len(versions) >= MAX_VERSIONS:
            raise ValueError(f"每个 Skill 最多保留 {MAX_VERSIONS} 个版本，请先删除不再需要的版本")
        now = datetime.now(UTC)
        snapshot = SkillVersion(
            skill_id=row.id,
            version=f"{now.astimezone(ZoneInfo('Asia/Shanghai')):%Y%m%d}-{uuid4().hex[:8]}",
            created_at=now,
            instruction=package.content,
            skill_assets=package.assets,
            content_hash=package.content_hash,
        )
        self.db.add(snapshot)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            await self.db.rollback()
            if getattr(exc.orig, "sqlstate", None) != "23505" and "UNIQUE constraint failed: skill_version." not in str(exc.orig):
                raise
            raise SkillConflict("历史版本冲突，请刷新后重试") from exc
        result = _version_summary(snapshot)
        await self.db.commit()
        return result

    async def _version_package(self, row: Skill, version: str) -> SkillPackage:
        snapshot = await self.repo.version(row.id, version)
        return await asyncio.to_thread(
            checked_package, row.slug, snapshot.instruction, snapshot.skill_assets, snapshot.content_hash
        )

    async def compare_version(
        self, user: User, slug: str, version: str, expected_revision: str, target: str | None = None
    ) -> SkillComparison:
        row = await self._get(
            user, slug, expected_revision=expected_revision, management_read=True, metadata_only=target is not None
        )
        source = await self._version_package(row, version)
        if target is None:
            other = await asyncio.to_thread(checked_package, slug, row.instruction, row.skill_assets, row.content_hash)
        else:
            other = await self._version_package(row, target)
        return await asyncio.to_thread(compare_packages, source, other)

    async def restore_version(self, user: User, slug: str, version: str, expected_revision: str) -> SkillDetail:
        row = await self._get(user, slug, expected_revision=expected_revision)
        _set_package(row, await self._version_package(row, version))
        return await self._commit_update(user, row)

    async def delete_version(self, user: User, slug: str, version: str, expected_revision: str) -> None:
        row = await self._get(user, slug, expected_revision=expected_revision, metadata_only=True)
        await self.db.delete(await self.repo.version(row.id, version))
        await self.db.commit()

    async def update(self, user: User, slug: str, patch: SkillPatch) -> SkillDetail:
        fields = patch.model_fields_set - {"expected_revision"}
        if not fields or any(getattr(patch, f) is None for f in fields - {"allowed_uids"}):
            raise ValueError("请提供有效的更新字段")
        row = await self._get(user, slug, expected_revision=patch.expected_revision)
        if patch.agent_slugs is not None:
            row.agents = await self.repo.agents(patch.agent_slugs)
        if patch.enabled is not None:
            row.enabled = patch.enabled
        if "allowed_uids" in fields:
            _set_sharing(row, patch.allowed_uids)
        # 旧表没有内容摘要。首次关联前验证原包并补齐摘要，避免到 Run 时才发现不可读。
        if "content" in fields or "files" in fields or (patch.agent_slugs and not row.content_hash):
            if sum(len(value.encode()) for value in (patch.files or {}).values() if value) > MAX_BYTES:
                raise ValueError("Skill 内容超过 8 MiB")
            assets = dict(row.skill_assets)
            for path, content in (patch.files or {}).items():
                if content is None:
                    if path not in assets:
                        raise LookupError("文件不存在")
                    del assets[path]
                else:
                    assets[path] = base64.b64encode(content.encode()).decode("ascii")
            content = patch.content if patch.content is not None else row.instruction
            _set_package(row, await asyncio.to_thread(SkillPackage.parse, content, assets))
        return await self._commit_update(user, row, invalidate=bool(fields & {"agent_slugs", "enabled", "allowed_uids"}))

    async def _commit_update(self, user: User, row: Skill, *, invalidate: bool = False) -> SkillDetail:
        row.updated_by = str(user.uid)
        row.revision = uuid4().hex
        await self.db.flush()
        await self.db.refresh(row, ["updated_at"])
        if invalidate:
            await self._invalidate(row, retain_access=True)
        result = _detail(row, user)
        await self.db.commit()
        return result

    async def _invalidate(self, row: Skill, *, retain_access: bool = False):
        retained = {str(a.slug) for a in row.agents} if retain_access and row.enabled else set()
        await skill_projection.finish_io(
            skill_projection.invalidate,
            row.slug,
            row.uid if row.visibility == "private" else None,
            retained,
            row.share_config.get("allowed_uids"),
        )

    async def delete(self, user: User, slug: str, expected_revision: str) -> None:
        row = await self._get(user, slug, expected_revision=expected_revision)
        await self._invalidate(row)
        await self.db.delete(row)
        await self.db.commit()

    async def prepare_for_run(
        self,
        *,
        uid: str,
        thread_id: str,
        agent_slug: str,
        builtin_root: str | Path | None = None,
        selected: list[str] | None = None,
        preload: list[str] | None = None,
    ) -> SkillRuntime:
        """在短事务中读取并发布，持有共享行锁直至文件操作完成。"""
        await self.repo.lock_view(uid, agent_slug)
        rows = await self.repo.list_for_user(uid, agent_slug=agent_slug, runtime=True)
        allowed = [row for row in rows if _can_read(row, uid) and agent_slug in {str(a.slug) for a in row.agents}]
        cached = await asyncio.to_thread(skill_projection.cached_revisions, uid, thread_id, agent_slug)
        packages = await self.repo.load_packages([s.id for s in allowed if cached.get(s.slug) != s.revision])
        versions = {}
        for row in allowed:
            scope = "builtin" if row.source_type == "builtin" else "personal" if row.visibility == "private" else "shared"
            versions[row.slug] = RuntimeSkill(
                row.slug, row.description, scope, row.revision, version=row.version, content_hash=row.content_hash,
            )
        return await skill_projection.finish_io(
            skill_projection.publish, uid, thread_id, agent_slug, builtin_root, versions, packages, selected, preload
        )
