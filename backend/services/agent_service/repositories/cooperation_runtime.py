"""按用户限定协作树，使用已有的会话和执行段行锁串行控制。"""

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.infrastructure.database.models import AgentRun, AgentRunRequest, AgentSession, AgentTurn
from backend.services.agent_service.errors import AgentRunConflictError

from .agent_session_repository import AgentSessionRepository


def tree_members(uid: str, root_id: str):
    return and_(
        AgentSession.uid == uid, AgentSession.deleted_at.is_(None),
        or_(
            AgentSession.tree_root_thread_id == root_id,
            and_(AgentSession.tree_root_thread_id.is_(None), AgentSession.thread_id == root_id),
        ),
    )


async def is_tree_stopped(db: AsyncSession, root: AgentSession) -> bool:
    """在已持有成员行锁的写路径上读最新树状态，不反向获取根行锁。"""
    root_id = root.tree_root_thread_id or root.thread_id
    stopped = await db.scalar(select(AgentSession.cooperation_stopped).where(
        tree_members(root.uid, root_id), AgentSession.thread_id == root_id,
    ))
    if stopped is None:
        raise LookupError("协作根会话不存在")
    return stopped


async def require_tree_running(db: AsyncSession, session: AgentSession) -> None:
    if await is_tree_stopped(db, session):
        raise AgentRunConflictError("协作树已停止，请先继续队列")


async def lock_tree(db: AsyncSession, uid: str, thread_id: str) -> tuple[AgentSession, list[AgentSession]]:
    member = await db.scalar(select(AgentSession).where(
        AgentSession.uid == uid, AgentSession.thread_id == thread_id, AgentSession.deleted_at.is_(None),
    ))
    if member is None:
        raise LookupError("协作会话不存在")
    root_id = member.tree_root_thread_id or member.thread_id
    # 新成员提交前持有父会话锁。在 READ COMMITTED 下，首次查询等待父锁时，
    # 同一事务新增的成员可能尚不可见，因此需要再读，直至没有未锁定的成员。
    locked = {}
    while True:
        stmt = select(AgentSession).where(tree_members(uid, root_id))
        if locked:
            stmt = stmt.where(AgentSession.id.not_in(list(locked)))
        rows = await db.execute(stmt.order_by(AgentSession.id).with_for_update().execution_options(populate_existing=True))
        new = rows.scalars().all()
        if not new:
            break
        locked.update({item.id: item for item in new})
    # 锁定后复核关系，断开连接的会话即使保留旧的根标识也不能发起或接收整树控制。
    accessible = AgentSessionRepository.accessible_sessions(uid, root_thread_id=root_id)
    live_ids = set((await db.execute(accessible.with_only_columns(AgentSession.id))).scalars())
    locked = {key: item for key, item in locked.items() if key in live_ids}
    root = next((item for item in locked.values() if item.thread_id == root_id), None)
    if root is None or member.id not in locked:
        raise LookupError("协作会话不存在")
    return root, list(locked.values())


async def pending_queues(db: AsyncSession, uid: str, members: list[AgentSession]) -> set[str]:
    rows = await db.execute(select(AgentRunRequest.thread_id).where(
        AgentRunRequest.uid == uid, AgentRunRequest.status == "queued",
        AgentRunRequest.thread_id.in_([session.thread_id for session in members]),
    ).distinct())
    return set(rows.scalars())


async def lock_input_queue(
    db: AsyncSession, uid: str, thread_id: str, *, user_input: bool = True,
) -> tuple[AgentSession, tuple[AgentSession, list[AgentSession]] | None]:
    """仅停止后的首次用户输入需要整树锁。先探测再按固定顺序加锁，避免持有子会话锁再反向锁根。"""
    if user_input:
        root = aliased(AgentSession)
        stopped = await db.scalar(
            select(root.cooperation_stopped).select_from(AgentSession)
            .join(root, root.thread_id == func.coalesce(AgentSession.tree_root_thread_id, AgentSession.thread_id))
            .where(AgentSession.uid == uid, AgentSession.thread_id == thread_id, root.uid == uid)
        )
        if stopped:
            tree = await lock_tree(db, uid, thread_id)
            return next(item for item in tree[1] if item.thread_id == thread_id), tree
    target = await AgentSessionRepository(db).get_agent_session_by_thread_id_for_user(
        thread_id=thread_id, user_id=uid, for_update=True,
    )
    if target is None:
        raise LookupError("当前会话不存在或已删除")
    return target, None


def _active_run():
    return or_(
        AgentRun.agent_status.in_(("pending", "queued", "running", "cancel_requested")),
        and_(
            AgentRun.agent_status == "interrupted",
            or_(AgentTurn.status == "waiting", and_(
                AgentRun.turn_id.is_(None), AgentRun.run_metadata["next_run_id"].as_string().is_(None),
            )),
        ),
    )


async def stopped_roots(db: AsyncSession) -> list[tuple[str, str]]:
    """只锁定仍有活跃执行的停止树，跳过已收尾的历史会话。"""
    member = aliased(AgentSession)
    active = (
        select(AgentRun.id).select_from(member)
        .join(AgentRun, AgentRun.agent_session_id == member.id)
        .outerjoin(AgentTurn, AgentTurn.current_run_id == AgentRun.id)
        .where(
            member.uid == AgentSession.uid, member.deleted_at.is_(None),
            func.coalesce(member.tree_root_thread_id, member.thread_id) == AgentSession.thread_id,
            AgentRun.uid == member.uid, _active_run(),
        ).exists()
    )
    roots = await db.execute(
        select(AgentSession.uid, AgentSession.thread_id).where(
            AgentSession.cooperation_stopped.is_(True), AgentSession.deleted_at.is_(None), active,
        )
    )
    return [(uid, thread_id) for uid, thread_id in roots]


async def tree_cleanup_pending(db: AsyncSession, members: list[AgentSession]) -> bool:
    return bool(await db.scalar(
        select(AgentRun.id).outerjoin(AgentTurn, AgentTurn.current_run_id == AgentRun.id)
        .where(
            AgentRun.agent_session_id.in_([item.id for item in members]),
            or_(
                AgentRun.runtime_cleanup_pending.is_(True), AgentRun.checkpoint_cleanup_pending.is_(True),
                AgentTurn.status == "cancel_requested",
            ),
        ).limit(1)
    ))


async def active_run_ids(db: AsyncSession, uid: str, members: list[AgentSession]) -> list[str]:
    """当前等待点也需要停止。不能取消已恢复轮次留下的历史中断段。"""
    rows = await db.execute(
        select(AgentRun.id)
        .outerjoin(AgentTurn, AgentTurn.current_run_id == AgentRun.id)
        .where(
            AgentRun.uid == uid,
            AgentRun.agent_session_id.in_([member.id for member in members]),
            _active_run(),
        ).order_by(AgentRun.id)
    )
    return list(rows.scalars())


async def lock_run_root(db: AsyncSession, run_id: str) -> AgentSession | None:
    """先锁根、再锁 Run。并发认领在同一根上串行，其他树不受影响。"""
    root = aliased(AgentSession)
    return await db.scalar(
        select(root).select_from(AgentRun)
        .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
        .join(root, root.thread_id == func.coalesce(AgentSession.tree_root_thread_id, AgentSession.thread_id))
        .where(
            AgentRun.id == run_id, AgentRun.uid == AgentSession.uid, root.uid == AgentSession.uid,
            AgentSession.deleted_at.is_(None), root.deleted_at.is_(None),
        )
        .with_for_update(of=root)
        .execution_options(populate_existing=True)
    )


async def deferred_member(db: AsyncSession, run_id: str) -> AgentRun | None:
    """在释放名额后优先唤醒本树最早退让的执行，最终名额仍在认领时分配。"""
    source = aliased(AgentSession)
    released = aliased(AgentRun)
    return await db.scalar(
        select(AgentRun)
        .join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
        .join(source, and_(
            source.uid == AgentSession.uid,
            func.coalesce(source.tree_root_thread_id, source.thread_id)
            == func.coalesce(AgentSession.tree_root_thread_id, AgentSession.thread_id),
        ))
        .join(released, released.agent_session_id == source.id)
        .where(
            released.id == run_id, released.uid == source.uid,
            AgentRun.uid == AgentSession.uid, AgentSession.deleted_at.is_(None),
            AgentRun.agent_status == "pending", AgentRun.worker_id.is_(None),
            AgentRun.run_metadata["cooperation_deferred_at"].as_string().is_not(None),
        )
        .order_by(AgentRun.created_at, AgentRun.id)
        .limit(1)
    )


async def occupied_slots(db: AsyncSession, member: AgentSession) -> int:
    root_id = member.tree_root_thread_id or member.thread_id
    return await db.scalar(
        select(func.count()).select_from(AgentRun).join(AgentSession, AgentSession.id == AgentRun.agent_session_id)
        .where(
            tree_members(member.uid, root_id), AgentRun.uid == member.uid,
            AgentRun.agent_status.in_(("running", "cancel_requested")), AgentRun.worker_id.is_not(None),
        )
    )
