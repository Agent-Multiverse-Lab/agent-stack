"""工具仅提交待审安装或改进线索。安装由登录用户单独确认。"""

import asyncio
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.models import AgentRun, SkillToolReceipt, User
from backend.services.agent_service.repositories import AgentRepository, AgentRunRepository, AgentSessionRepository
from backend.services.agent_service.sessions.access import dialog_run_type, require_thread
from backend.services.extension_service.skills.package import MAX_BYTES, SkillPackage
from backend.services.extension_service.skills.service import ExpiredDraft, SkillInstall, SkillService
from backend.services.workspace_service.bindings import open_workdir
from backend.services.workspace_service.filesystem import WorkspaceFiles
from backend.services.workspace_service.paths import workspace_paths


class SkillToolReview(BaseModel):
    action: Literal["install_skill", "mark_for_improvement"]
    status: Literal["pending", "confirmed", "saved"]
    agent_slug: str
    slug: str | None = None
    reason: str | None = None
    source: str | None = None
    content: str | None = None
    files: list[str] | None = None
    expires_at: datetime | None = None


def _read_package(uid: str, thread_id: str, workdir: str | None, source: str) -> SkillPackage:
    if not source.startswith("/workspace/") or PurePosixPath(source).suffix.lower() not in {".md", ".zip"}:
        raise ValueError("请选择当前 /workspace 下的 Markdown 或 ZIP 技能包")
    try:
        files = open_workdir(uid, workdir) if workdir is not None else WorkspaceFiles(workspace_paths(uid, thread_id)[0])
        data = files.download(source, max_bytes=MAX_BYTES)
    except (ValueError, OSError) as exc:
        raise ValueError("无法读取工作区技能包，请确认路径、文件类型和 8 MiB 上限") from exc
    return SkillPackage.upload(PurePosixPath(source).name, data)


async def _session(db: AsyncSession, run: AgentRun):
    session = await require_thread(AgentSessionRepository(db), run.uid, run.thread_id)
    if session.id != run.agent_session_id or session.agent_id != run.agent_id:
        raise LookupError("当前会话的智能体已变更")
    if not await AgentRepository(db).get_by_slug_for_run_type(run.agent_id, await dialog_run_type(db, session)):
        raise LookupError("当前智能体不可用")
    return session


async def record_skill_tool(db: AsyncSession, runtime, action: str, arguments: dict) -> dict:
    context = getattr(runtime, "context", None)
    call_id = getattr(runtime, "tool_call_id", None)
    if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 256 or not all(
        getattr(context, key, None) for key in ("uid", "thread_id", "run_id", "request_id", "worker_id")
    ):
        raise ValueError("未绑定真实执行或工具调用")
    repo = AgentRunRepository(db)
    try:
        run = await repo.lock_output_persistence(
            context.run_id, worker_id=context.worker_id, uid=context.uid,
            agent_session_thread_id=context.thread_id, request_id=context.request_id,
        )
    except (ValueError, RuntimeError) as exc:
        raise ValueError("执行身份或租约已失效") from exc
    if run is None or run.agent_status != "running":
        raise ValueError("执行已经停止")
    execution = await repo.agent_run_execution_repo.get_active_execution(run.id, worker_id=context.worker_id)
    if not execution or execution.status != "running":
        raise ValueError("执行租约已失效")
    user = await db.scalar(select(User).where(User.uid == run.uid, User.is_active.is_(True)))
    if user is None:
        raise LookupError("执行账号不可用")
    session = await _session(db, run)
    row = await db.scalar(select(SkillToolReceipt).where(
        SkillToolReceipt.run_id == run.id, SkillToolReceipt.tool_call_id == call_id,
    ))
    if row:
        if (row.action, row.arguments) != (action, arguments):
            raise ValueError("同一工具调用不能改变操作或参数")
    else:
        row = SkillToolReceipt(run_id=run.id, tool_call_id=call_id, action=action, arguments=arguments)
        if action == "install_skill":
            package = await asyncio.to_thread(_read_package, run.uid, run.thread_id, session.workdir_path, arguments["source"])
            if arguments.get("skill_names") and arguments["skill_names"] != [package.slug]:
                raise ValueError("技能包名称与指定的技能不一致")
            draft = await SkillService(db).stage_draft(user, package)
            row.draft_id, row.slug = draft.id, package.slug
        db.add(row)
        await db.flush()
    result = {"id": row.id, "run_id": run.id}
    if action == "install_skill":
        result.update(slug=row.slug, status="confirmed" if row.confirmed else "awaiting_user_confirmation")
    else:
        result["saved"] = True
    return result


async def review_skill_tool(service: SkillService, user: User, receipt_id: str, *, confirm: bool = False) -> SkillToolReview:
    db = service.db
    query = (
        select(SkillToolReceipt, AgentRun)
        .join(AgentRun, AgentRun.id == SkillToolReceipt.run_id)
        .where(SkillToolReceipt.id == receipt_id, AgentRun.uid == user.uid)
    )
    if confirm:
        query = query.with_for_update(of=SkillToolReceipt)
    match = (await db.execute(query)).one_or_none()
    if not match or not user.is_active:
        raise LookupError("未找到工具记录")
    row, run = match
    await _session(db, run)
    if row.action == "mark_for_improvement":
        if confirm:
            raise ValueError("改进线索不可安装")
        return SkillToolReview(action=row.action, status="saved", agent_slug=run.agent_id, reason=row.arguments["reason"])
    result = SkillToolReview(
        action=row.action, status="confirmed", agent_slug=run.agent_id, slug=row.slug, source=row.arguments["source"],
    )
    if row.confirmed:
        return result
    if confirm:
        # 安装服务在同一事务中消费草稿、提交私有安装和确认状态。
        row.confirmed = True
        await service.install(user, row.draft_id, SkillInstall(agent_slugs=[run.agent_id]), shared=False)
        return result
    draft = await service.repo.draft(user.uid, row.draft_id)
    if not draft or draft.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise ExpiredDraft("安装草稿已过期，请重新准备")
    result.status = "pending"
    result.content = draft.instruction
    result.files = sorted(draft.skill_assets)
    result.expires_at = draft.expires_at.replace(tzinfo=UTC)
    return result
