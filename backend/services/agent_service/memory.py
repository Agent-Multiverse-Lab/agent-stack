"""个人记忆管理、Agent 有界读取与精确修改。"""

import re
from html import escape

from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database import session_context
from backend.infrastructure.database.models import UserMemory
from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.mem0_index import index_entry, prioritize
from backend.services.agent_service.repositories.memory import account_memory, run_memory
from backend.services.agent_service.repositories.memory import is_memory_enabled as is_memory_enabled

MEMORY_PATH = "/agents/MEMORY.md"
MEMORY_ARGUMENT_MAX_BYTES = 4 * 1024
MEMORY_PROMPT_MAX_BYTES = 24 * 1024
MEMORY_MAX_BYTES = 128 * 1024


class MemoryConflict(ValueError):
    """本人管理页面的草稿已落后于已保存版本。"""


async def manage_memory(
    db: AsyncSession, uid: str, *, revision: int, content: str | None, enable_memory: bool | None,
) -> UserMemory:
    """即使关闭自动记忆，本人仍可整理、清空和重新启用。"""
    if content is None and enable_memory is None:
        raise ValueError("缺少记忆修改内容")
    memory = await account_memory(db, uid, lock=True)
    if memory.revision != revision:
        raise MemoryConflict("记忆已更新，请重新加载")
    value = memory.content if content is None else content
    enabled = memory.enable_memory if enable_memory is None else enable_memory
    if (value, enabled) != (memory.content, memory.enable_memory):
        _save(db, memory, value, enabled)
        await db.flush()
    return memory


async def load_memory_prompt(context: BaseContext) -> str | None:
    """只在构造主图时读取当前账户的 UTF-8 前缀，隔离提示词中的数据边界。"""
    if not getattr(context, "worker_id", ""):
        return None
    async with session_context() as db:
        memory = await run_memory(db, context)
        if memory is None:
            return None
        content = memory.content
    ranked = await prioritize(context.uid, getattr(context, "memory_query", ""), content)
    data = escape(ranked, quote=False).encode("utf-8")
    prompt = data[:MEMORY_PROMPT_MAX_BYTES].decode("utf-8", errors="ignore")
    if len(data) > MEMORY_PROMPT_MAX_BYTES:
        prompt += "\n[记忆已截断，可在账户设置中整理完整内容]"
    return prompt


async def remember_memory(context: BaseContext, content: str, replaces: str | None = None) -> dict:
    """仅向持有当前租约的主 Agent 返回更新回执，不回显其他记忆。"""
    for arg in (content,) if replaces is None else (content, replaces):
        if not isinstance(arg, str) or not arg.strip() or "\0" in arg:
            raise ValueError("记忆内容和纠正原文必须是非空文本")
        if len(arg.encode("utf-8")) > MEMORY_ARGUMENT_MAX_BYTES:
            raise ValueError("单项记忆不能超过 4 KiB")

    async with session_context() as db:
        memory = await run_memory(db, context, lock=True)
        if memory is None:
            raise ValueError("记忆已关闭或当前执行无权更新")
        updated, start, end = _update(memory.content, content.strip(), replaces)
        changed = updated != memory.content
        if changed:
            _save(db, memory, updated, True)
        receipt = {
            "status": "updated" if changed else "unchanged",
            "path": MEMORY_PATH,
            "start_line": updated.count("\n", 0, start) + 1,
            "end_line": updated.count("\n", 0, end) + 1,
            "size": len(updated.encode("utf-8")),
        }
    if changed:
        await index_entry(context.uid, content.strip())
    return receipt


def _save(db: AsyncSession, memory: UserMemory, content: str, enabled: bool) -> None:
    if "\0" in content or len(content.encode("utf-8")) > MEMORY_MAX_BYTES:
        raise ValueError("记忆须为不含空字符的 UTF-8 文本，最多 128 KiB")
    memory.content = content
    memory.enable_memory = enabled
    memory.revision += 1
    db.add(memory)


def _update(current: str, content: str, replaces: str | None) -> tuple[str, int, int]:
    """返回更新后的正文及命中区间，忽略重复内容中的空白差异，纠正须逐字唯一匹配。"""
    if replaces is not None:
        start = current.find(replaces)
        if start == -1 or current.find(replaces, start + 1) != -1:
            raise ValueError("memory_conflict: 纠正原文须在记忆中精确且唯一匹配")
        return current[:start] + content + current[start + len(replaces):], start, start + len(content)

    pattern = r"\s+".join(map(re.escape, content.split()))
    match = re.search(pattern, current)
    if match:
        return current, match.start(), match.end()
    prefix = current.rstrip()
    if prefix:
        prefix += "\n\n"
    return prefix + content + "\n", len(prefix), len(prefix) + len(content)
