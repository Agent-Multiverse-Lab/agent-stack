"""面向主 Agent 的历史消息授权与有界只读投影。"""

import json

from sqlalchemy.ext.asyncio import AsyncSession

from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.repositories.thread_messages import ThreadMessagesRepository

SEARCH_BYTES = 16 * 1024
READ_BYTES = 64 * 1024
MESSAGE_BYTES = 8 * 1024
MESSAGES_BYTES = 32 * 1024
MAX_TOOLS = 10


async def history_for_run(db: AsyncSession, context: BaseContext) -> ThreadMessagesRepository | None:
    """构图和每次调用都验证执行身份与账户开关。"""
    if not all(getattr(context, key, None) for key in ("uid", "thread_id", "run_id", "request_id", "worker_id")):
        return None

    from backend.services.agent_service.memory import is_memory_enabled

    repo = ThreadMessagesRepository(db, context.uid)
    if await repo.active_caller(context) and await is_memory_enabled(db, context.uid):
        return repo
    return None


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _clip(text: str, budget: int) -> str:
    return text[:budget].encode("utf-8")[:budget].decode("utf-8", errors="ignore")


def _message(row, content: str) -> dict:
    return {
        "message_id": row.id,
        "role": "assistant" if row.role == "ai" else row.role,
        "content": content,
        **({"truncated": True} if len(content) < len(row.content) else {}),
    }


async def search_history(repo: ThreadMessagesRepository, query: str, limit: int) -> dict:
    """只返回命中位置附近的文本和读取窗口所需的标识。"""
    query = query.strip()
    if not query or len(query) > 256 or "\0" in query:
        raise ValueError("搜索词须为 1 至 256 个字符")
    rows = await repo.search(query, max(1, min(limit, 10)))
    items = []
    for row in rows:
        start = max(0, row.content.lower().find(query.lower()) - 72)
        snippet = _clip(row.content[start:start + 180], 512)
        item = {"thread_id": row.thread_id, "title": row.title, **_message(row, snippet)}
        if _size({"items": [*items, item], "truncated": True}) > SEARCH_BYTES:
            return {"items": items, "truncated": True}
        items.append(item)
    return {"items": items}


async def read_history(
    repo: ThreadMessagesRepository, thread_id: str, message_id: int | None, limit: int, include_tools: bool,
) -> dict:
    """优先保留指定锚点或最近的消息，最后按会话顺序返回。"""
    if not thread_id.strip() or len(thread_id) > 64 or "\0" in thread_id:
        raise ValueError("无效的会话标识")
    if message_id is not None and not 0 < message_id < 2**31:
        raise ValueError("无效的消息标识")
    title, rows = await repo.read(thread_id, message_id, max(1, min(limit, 20)), include_tools)
    messages, calls = [], []
    result = {"thread_id": thread_id, "title": title, "messages": messages, "tool_calls": calls}
    remaining = MESSAGES_BYTES
    focus = next((i for i, row in enumerate(rows) if row.id == message_id), len(rows) - 1)
    # 预留截断标记和 JSON 分隔符，正文中控制字符转义后可能显著变长。
    space = READ_BYTES - _size({**result, "truncated": True})
    for index in sorted(range(len(rows)), key=lambda i: abs(i - focus)):
        row = rows[index]
        item = _message(row, _clip(row.content, min(MESSAGE_BYTES, remaining)))
        size = _size(item) + 2
        if not remaining or size > space:
            result["truncated"] = True
            break
        messages.append(item)
        space -= size
        remaining -= len(item["content"].encode("utf-8"))
        if item.get("truncated"):
            result["truncated"] = True

    order = {row.id: i for i, row in enumerate(rows)}
    messages.sort(key=lambda item: order[item["message_id"]])
    if include_tools and messages:
        tool_rows = await repo.tools(thread_id, [item["message_id"] for item in messages], MAX_TOOLS + 1)
        for call in tool_rows:
            tool = {"name": call.name, "status": call.status}
            size = _size(tool) + 2
            if len(calls) == MAX_TOOLS or size > space:
                result["truncated"] = True
                break
            calls.append(tool)
            space -= size
    return result
