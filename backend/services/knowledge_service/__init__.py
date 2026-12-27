"""知识处理与检索。解析器可独立导入，按需加载完整检索流程。"""

from .base import (
    BaseKnowledge,
    KnowledgeRecord,
    KnowledgeSearch,
)
from .embedding import EmbeddedChunk, EmbeddingService
from .factory import (
    KnowledgeFactory,
    KnowledgeType,
)
from .flow.types import DocumentBlock, DocumentChunk, ParsedDocument

__all__ = [
    "BaseKnowledge",
    "DocumentBlock",
    "DocumentChunk",
    "EmbeddedChunk",
    "EmbeddingService",
    "KnowledgeFactory",
    "KnowledgeRecord",
    "KnowledgeSearch",
    "KnowledgeType",
    "ParsedDocument",
    "agent_document",
    "agent_list_bases",
    "agent_search_files",
    "agent_search",
    "search",
]


def __getattr__(name: str):
    if name in {"search", "agent_search", "agent_document", "agent_list_bases", "agent_search_files"}:
        from . import operations

        return getattr(operations, name)
    raise AttributeError(name)
