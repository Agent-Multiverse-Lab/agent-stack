import base64
import binascii
import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.configs import config
from backend.infrastructure.database import AgentSession
from backend.infrastructure.database.models import User
from backend.services.agent_service.execution.input_config import SESSION_OPTIONS, read_config_snapshot, session_config, skill_selection
from backend.services.agent_service.execution.queue_control import get_thread_queue_state
from backend.services.agent_service.execution.waitpoints import build_agent_interrupt_message
from backend.services.agent_service.projects import create_implicit_project
from backend.services.agent_service.repositories import AgentInputQueueRepository, AgentRepository, AgentRunRepository, AgentSessionRepository, AgentTurnRepository, ProjectRepository
from backend.services.agent_service.repositories.input_receipt import AgentInputReceiptRepository
from backend.services.agent_service.sessions.access import require_root_thread, require_thread
from backend.services.agent_service.sessions.public_items import list_session_items
from backend.services.agent_service.sessions.public_resources import run_response, thread_summary
from backend.services.identity_service import get_user_by_uid
from backend.services.model_service import get_enabled_model
from backend.services.workspace_service import require_workdir

_THREAD_CURSOR_VERSION = 2
_RESERVED_METADATA = {"config_snapshot", "backend_id", "model", "tool_approval_mode", *SESSION_OPTIONS}


class ThreadConflictError(RuntimeError):
    """对话操作与当前运行状态冲突。"""


def _thread_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if metadata and _RESERVED_METADATA.intersection(metadata):
        raise ValueError("会话配置请使用 config_snapshot，不能写入 metadata")
    return dict(metadata or {})


async def _apply_session_config(db: AsyncSession, snapshot: dict, changes: dict) -> dict:
    """只允许会话所有者调整模型和技能，角色默认值与审批授权由服务端管理。"""
    if changes.keys() - SESSION_OPTIONS:
        raise ValueError("不支持的会话配置")
    result = {**snapshot, **skill_selection(changes)}
    if "model_spec" in changes:
        model = changes["model_spec"]
        if model is not None:
            model = (await get_enabled_model(db, model, category="chat")).model_ref
        result["model_spec"] = model
    return result


async def create_thread(
    db: AsyncSession,
    *,
    uid: str,
    agent_id: str,
    title: str | None,
    metadata: dict[str, Any] | None,
    config_snapshot: dict | None = None,
    project_id: str | None = None,
    idempotency_key: str | None = None,
) -> AgentSession:
    """创建当前用户绑定顶层 Agent 的对话。"""
    user = await get_user_by_uid(db, uid)
    if user is None:
        raise LookupError("用户不存在")
    thread_id = str(uuid.uuid4())
    if idempotency_key:
        # 首次创建尚无会话行，锁定用户后让同键重试复用首次创建的顶层会话。
        await db.scalar(select(User.uid).where(User.uid == uid).with_for_update())
        thread_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"session:{uid}:{idempotency_key}"))
        receipt, replay = await AgentInputReceiptRepository(db).accept_locked(
            uid, thread_id, idempotency_key, "session.create",
            {"agent_id": agent_id, "project_id": project_id, "title": title, "metadata": metadata, "config_snapshot": config_snapshot},
        )
        if replay:
            return await require_root_thread(AgentSessionRepository(db), uid, thread_id)
        db.add(receipt)
    project = None
    if project_id is not None:
        project = await ProjectRepository(db).require_for_user(uid, project_id, for_update=True)

    agent = await AgentRepository(db).get_by_slug_for_run_type(
        slug=agent_id,
        run_type="chat",
    )
    if agent is None:
        raise LookupError("智能体不存在")

    title_text = (title or "").strip() or "新对话"
    thread_metadata = _thread_metadata(metadata)
    defaults = session_config(agent)
    changes = dict(config_snapshot or {})
    changes.setdefault("model_spec", defaults.get("model_spec") or config.default_chat_model or None)
    snapshot = await _apply_session_config(db, defaults, changes)
    if project is None:
        project = await create_implicit_project(db, uid=uid)
    else:
        await require_workdir(uid, project.workdir_path)

    return await AgentSessionRepository(db).create_agent_session(
        uid=uid,
        thread_id=thread_id,
        agent_slug=str(agent.slug),
        title=title_text,
        agent_session_metadata=thread_metadata,
        config_snapshot=snapshot,
        workdir_path=project.workdir_path,
        project_id=project.project_id,
    )


async def list_threads(
    db: AsyncSession,
    *,
    uid: str,
    limit: int,
    cursor: str | None = None,
    query: str | None = None,
    project_id: str | None = None,
    unassigned: bool = False,
    pinned: bool | None = None,
) -> dict[str, Any]:
    """分页列出或搜索当前用户的顶层对话。"""
    if project_id is not None:
        if unassigned:
            raise ValueError("不能同时筛选指定项目与未归组会话")
        project_id = project_id.strip()
        if not project_id:
            raise ValueError("项目 ID 不能为空")
        await ProjectRepository(db).require_for_user(uid, project_id)
    query_text = None
    if query is not None:
        query_text = query.strip()
        if not query_text:
            raise ValueError("对话搜索词不能为空")

    before_activity_at = None
    before_id = None
    before_pinned_at = None
    if cursor is not None:
        before_activity_at, before_id, before_pinned_at = _decode_cursor(cursor)

    rows = await AgentSessionRepository(db).list_top_level_for_user(
        uid=uid,
        limit=limit + 1,
        query=query_text,
        before_activity_at=before_activity_at,
        before_id=before_id,
        before_pinned_at=before_pinned_at,
        project_id=project_id,
        unassigned=unassigned,
        pinned=pinned,
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        agent_session, last_activity_at = page[-1]
        next_cursor = _encode_cursor(
            last_activity_at,
            int(agent_session.id),
            agent_session.pinned_at,
        )

    views = await AgentTurnRepository(db).list_current_views(session_ids=[session.id for session, _ in page], uid=uid)
    return {
        "items": [
            thread_summary(agent_session, views.get(agent_session.id))
            for agent_session, _ in page
        ],
        "next_cursor": next_cursor,
    }


async def get_thread_detail(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    message_limit: int,
    before_message_id: int | None = None,
) -> dict[str, Any]:
    """加载当前用户会话及一页持久化消息，包括有效协作成员。"""
    agent_sessions = AgentSessionRepository(db)
    agent_session = await require_thread(agent_sessions, uid, thread_id)
    history = await list_session_items(
        db, agent_session, message_limit=message_limit, before_message_id=before_message_id, public=False,
    )
    views = await AgentTurnRepository(db).list_current_views(session_ids=[agent_session.id], uid=uid)
    view = views.get(agent_session.id)
    run_repository = AgentRunRepository(db)
    if view is not None:
        turn, current, _ = view
        active_run = current if turn.status in {"running", "cancel_requested"} or (
            turn.status == "waiting" and (turn.waitpoint or {}).get("kind") == "cooperation"
        ) else None
        pending_interaction_run = current if (
            turn.status == "waiting" and (turn.waitpoint or {}).get("kind") == "human"
            and current is not None and current.agent_status == "interrupted"
            and turn.waitpoint.get("run_id") == current.id
        ) else None
    else:
        # 迁移前没有轮次的记录仍可恢复。
        active_run = await run_repository.get_latest_active_for_thread(
            uid=uid,
            thread_id=thread_id,
        )
        pending_interaction_run = await run_repository.get_pending_interaction_run(
            uid=uid,
            thread_id=thread_id,
        )
    queued_requests = await AgentInputQueueRepository(db).list_queued_for_thread(
        thread_id,
        uid=uid,
    )
    queue_state = await get_thread_queue_state(
        db=db,
        uid=uid,
        thread_id=thread_id,
        head=queued_requests[0] if queued_requests else None,
        queue_paused=agent_session.queue_paused,
        head_loaded=True,
        run_repo=run_repository,
        active_run=active_run,
        active_run_loaded=True,
        pending_interaction=pending_interaction_run,
        pending_interaction_loaded=True,
    )
    pending_interaction = None
    if pending_interaction_run is not None:
        interrupt_value = dict(pending_interaction_run.run_metadata or {}).get(
            "interrupt"
        )
        pending_interaction = {
            **build_agent_interrupt_message(
                interrupt_value,
                thread_id=str(pending_interaction_run.thread_id),
                run_id=str(pending_interaction_run.id),
            ),
            "created_by_run_id": str(pending_interaction_run.id),
        }
    return {
        "thread": thread_summary(agent_session, view),
        **history,
        "active_run": run_response(active_run),
        "pending_interaction": pending_interaction,
        "queued_requests": [
            {
                "request_id": str(item.request_id),
                "dispatch_policy": str(item.dispatch_policy),
                "queue_seq": item.queue_seq,
                "model_spec": read_config_snapshot(item.agent_request_config).get("model_spec"),
                "content": item.content,
                "created_at": item.created_at,
            }
            for item in queued_requests
        ],
        "queue_state": queue_state.model_dump(),
    }


async def update_thread(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
    fields: set[str],
    title: str | None,
    metadata: dict[str, Any] | None,
    config_snapshot: dict | None = None,
    pinned: bool | None = None,
) -> dict[str, Any]:
    """更新当前用户对话的可变字段。"""
    allowed_fields = {"title", "metadata", "pinned", "config_snapshot"}
    if not fields or not fields.issubset(allowed_fields):
        raise ValueError("未提供可更新的对话字段")

    agent_sessions = AgentSessionRepository(db)
    agent_session = await agent_sessions.get_top_level_for_user(uid=uid, thread_id=thread_id, for_update=True)
    if agent_session is None:
        raise LookupError("当前会话不存在")
    title_text = str(agent_session.title)
    thread_metadata = agent_session.agent_session_metadata
    snapshot = None
    if "config_snapshot" in fields:
        if not config_snapshot:
            raise ValueError("请提供要更新的会话配置")
        snapshot = await _apply_session_config(db, agent_session.config_snapshot, config_snapshot)
    if "title" in fields:
        if title is None or not title.strip():
            raise ValueError("对话标题不能为空")
        title_text = title.strip()
    if "metadata" in fields:
        if metadata is None:
            raise ValueError("对话 metadata 必须是对象")
        thread_metadata = _thread_metadata(metadata)

    organization = {}
    if "pinned" in fields:
        if pinned is None:
            raise ValueError("置顶状态不能为 null")
        organization["pinned"] = pinned

    agent_session = await agent_sessions.update_agent_session(
        agent_session,
        title=title_text,
        agent_session_metadata=thread_metadata,
        config_snapshot=snapshot,
        organization=organization,
    )
    views = await AgentTurnRepository(db).list_current_views(session_ids=[agent_session.id], uid=uid)
    return thread_summary(agent_session, views.get(agent_session.id))


async def delete_thread(
    db: AsyncSession,
    *,
    uid: str,
    thread_id: str,
) -> None:
    """确认没有活动 Run 后软删除根对话及内部子对话。"""
    agent_sessions = AgentSessionRepository(db)
    agent_session = await require_root_thread(agent_sessions, uid, thread_id)
    agent_session_tree = await agent_sessions.list_tree_for_user(
        root_agent_session_id=int(agent_session.id),
        uid=uid,
        for_update=True,
    )
    agent_session_ids = [int(item.id) for item in agent_session_tree]
    if await AgentRunRepository(db).has_active_for_agent_sessions(
        agent_session_ids=agent_session_ids,
        uid=uid,
    ):
        raise ThreadConflictError("当前对话仍有未结束的 Agent Run")

    queue_repo = AgentInputQueueRepository(db)
    for item in agent_session_tree:
        await queue_repo.cancel_all_queued_for_thread(str(item.thread_id), uid=uid)

    await agent_sessions.soft_delete_tree(
        agent_session_ids=agent_session_ids,
        uid=uid,
    )


def _encode_cursor(activity_at: datetime, agent_session_id: int, pinned_at: datetime | None = None) -> str:
    """编码稳定且不透明的对话列表游标。"""
    payload = json.dumps(
        {
            "version": _THREAD_CURSOR_VERSION,
            "activity_at": activity_at.isoformat(),
            "agent_session_id": agent_session_id,
            "pinned_at": pinned_at.isoformat() if pinned_at is not None else None,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, int, datetime | None]:
    """校验并解码对话列表游标。"""
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.b64decode(
            (cursor + padding).encode(),
            altchars=b"-_",
            validate=True,
        )
        payload = json.loads(raw.decode())
        if (
            not isinstance(payload, dict)
            or payload.get("version") != _THREAD_CURSOR_VERSION
        ):
            raise ValueError

        activity_at = datetime.fromisoformat(payload["activity_at"])
        # 接受改名前已发出的分页游标，新游标只写 agent_session_id。
        agent_session_id = int(payload.get("agent_session_id", payload.get("conversation_id")))
        if activity_at.tzinfo is None or agent_session_id <= 0:
            raise ValueError
        pinned_at = datetime.fromisoformat(payload["pinned_at"]) if payload["pinned_at"] is not None else None
        if pinned_at is not None and pinned_at.tzinfo is None:
            raise ValueError
        return activity_at, agent_session_id, pinned_at
    except (
        binascii.Error,
        KeyError,
        TypeError,
        UnicodeDecodeError,
        ValueError,
    ) as exc:
        raise ValueError("无效的对话列表游标") from exc
