"""管理者为一个知识库签发、查看与撤销只读 MCP 密钥。"""

import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Response
from sqlalchemy import delete, select

from backend.api.dependencies.knowledge import Database, Manage
from backend.api.responses.knowledge import KnowledgeRoute
from backend.api.router.knowledge.schemas import IssuedMcpKey, McpKeyInfo, McpKeyRequest
from backend.infrastructure.database.models import KnowledgeMcpKey
from backend.services.knowledge_service.mcp import KEY_PREFIX

router = APIRouter(prefix="/knowledge/bases/{kb_id}/mcp-keys", route_class=KnowledgeRoute, tags=["knowledge"])


@router.get("")
async def list_keys(scope: Manage, db: Database) -> list[McpKeyInfo]:
    rows = await db.scalars(
        select(KnowledgeMcpKey)
        .where(KnowledgeMcpKey.kb_id == scope[0].kb_id, KnowledgeMcpKey.expires_at > datetime.now(UTC))
        .order_by(KnowledgeMcpKey.created_at.desc())
    )
    return [McpKeyInfo.model_validate(row) for row in rows]


@router.post("", status_code=201)
async def issue_key(payload: McpKeyRequest, scope: Manage, db: Database, response: Response) -> IssuedMcpKey:
    base, actor, _ = scope
    if base.status != "active":
        raise ValueError("请先启用知识库")
    token = KEY_PREFIX + secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    entry = KnowledgeMcpKey(
        id=uuid4().hex,
        kb_id=base.kb_id,
        uid=actor.uid,
        name=payload.name,
        prefix=token[:13],
        digest=sha256(token.encode()).hexdigest(),
        created_at=now,
        expires_at=now + timedelta(days=payload.ttl_days),
    )
    db.add(entry)
    public = McpKeyInfo.model_validate(entry)
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return IssuedMcpKey(**public.model_dump(), token=token)


@router.delete("/{key_id}")
async def revoke_key(key_id: str, scope: Manage, db: Database):
    result = await db.execute(
        delete(KnowledgeMcpKey).where(KnowledgeMcpKey.id == key_id, KnowledgeMcpKey.kb_id == scope[0].kb_id)
    )
    if not result.rowcount:
        raise LookupError("密钥不存在")
    await db.commit()
    return {"revoked": True}
