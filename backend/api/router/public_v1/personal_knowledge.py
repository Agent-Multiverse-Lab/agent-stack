"""本人知识库的只读目录与检索，不继承管理员的受管库权限。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import AuthenticatedUser
from backend.infrastructure.database import get_db
from backend.infrastructure.database.models import KnowledgeBase
from backend.services.knowledge_service import operations as knowledge_service

from .schemas import PersonalBase, PersonalQuery, PersonalResults

router = APIRouter(prefix="/v1/knowledge/tools", tags=["knowledge-public-v1"])
Database = Annotated[AsyncSession, Depends(get_db)]


def _available(base: KnowledgeBase) -> bool:
    return base.status == "active" and not base.settings.get("_managed")


@router.get("/list_kbs", response_model=list[PersonalBase])
async def list_kbs(user: AuthenticatedUser, db: Database):
    bases = await knowledge_service.list_knowledge_bases(db, uid=user.uid)
    return [PersonalBase(kb_id=base.kb_id, name=base.name) for base in bases if _available(base)]


@router.post("/query_kb", response_model=PersonalResults)
async def query_kb(payload: PersonalQuery, user: AuthenticatedUser, db: Database):
    try:
        base = await knowledge_service.get_knowledge_base(db, uid=user.uid, kb_id=payload.kb_id)
        if not _available(base):
            raise LookupError
        return await knowledge_service.search_chunks(
            db, uid=user.uid, kb_id=base.kb_id, query=payload.query, limit=payload.limit,
        )
    except (LookupError, PermissionError):
        raise HTTPException(404, "知识库不存在") from None
    except ValueError:
        # 知识源的配置校验错误可能包含连接参数。
        raise HTTPException(422, "无法检索，请核对查询和知识库配置") from None
