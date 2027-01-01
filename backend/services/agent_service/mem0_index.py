"""可选的 Mem0 v3 索引。只有账户正文中的完整段落可以进入提示。"""

import asyncio
import logging
import os

import httpx

logger = logging.getLogger(__name__)


async def _post(uid: str, operation: str, body: dict) -> list:
    allowed = os.getenv("MEM0_ALLOWED_UIDS", "").split(",")
    key = os.getenv("MEM0_API_KEY", "").strip()
    if not uid or uid not in {item.strip() for item in allowed} or not key:
        return []
    url = os.getenv("MEM0_BASE_URL", "").rstrip("/")
    if not url.startswith("https://") or not key.isascii() or not key.isprintable():
        return []
    try:
        async with asyncio.timeout(3), httpx.AsyncClient(timeout=2, trust_env=False) as client:
            response = await client.post(
                f"{url}/v3/memories/{operation}/",
                headers={"Authorization": f"Token {key}"},
                json=body,
            )
            response.raise_for_status()
            if operation == "add":
                return []
            data = response.json()
            if isinstance(data, dict) and isinstance(data.get("results"), list):
                return data["results"]
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        pass
    logger.warning("Mem0 %s 失败，继续使用账户记忆", operation)
    return []


async def index_entry(uid: str, content: str) -> None:
    await _post(uid, "add", {
        "user_id": uid, "infer": False,
        "messages": [{"role": "user", "content": content}],
    })


async def prioritize(uid: str, query: str, content: str) -> str:
    """只调整本地段落的顺序。远端无法添加、修改或恢复已删除的文本。"""
    if not content or not query.strip():
        return content
    rows = await _post(uid, "search", {
        "query": query[:2048], "filters": {"user_id": uid}, "top_k": 5,
    })
    if not rows:
        return content
    paragraphs = content.split("\n\n")
    selected = []
    for row in rows[:5]:
        if not isinstance(row, dict) or row.get("user_id") != uid:
            continue
        value = row.get("memory")
        if isinstance(value, str) and value.strip():
            for i, paragraph in enumerate(paragraphs):
                if paragraph.strip() == value.strip() and i not in selected:
                    selected.append(i)
                    break
    return "\n\n".join(
        [paragraphs[i] for i in selected] + [p for i, p in enumerate(paragraphs) if i not in selected]
    )
