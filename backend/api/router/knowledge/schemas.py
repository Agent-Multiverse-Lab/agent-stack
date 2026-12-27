"""知识库接口的请求与响应 Schema。"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.api.router.tasks.schemas import TaskDetail as TaskDetail
from backend.services.knowledge_service.catalog import BaseInput as BaseInput
from backend.services.knowledge_service.catalog import CreatableKnowledgeType as CreatableKnowledgeType
from backend.services.knowledge_service.catalog import CreateBase as CreateBase
from backend.services.knowledge_service.evaluation.jobs import Question as Question
from backend.services.knowledge_service.imports import Manifest as Manifest
from backend.services.knowledge_service.schemas import KnowledgeBaseUpdate as KnowledgeBaseUpdate
from backend.services.knowledge_service.schemas import KnowledgeFileUpdate as KnowledgeFileUpdate
from backend.services.knowledge_service.schemas import KnowledgeFolderCreate as KnowledgeFolderCreate
from backend.services.knowledge_service.schemas import KnowledgeSearchOptions, Processing


class McpKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")
    ttl_days: int = Field(default=30, ge=1, le=365)


class McpKeyInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    prefix: str
    created_at: datetime
    expires_at: datetime


class IssuedMcpKey(McpKeyInfo):
    token: str


class KnowledgeBaseCreateRequest(BaseModel):
    """知识库创建请求。"""

    name: str = Field(min_length=1, max_length=255)
    description: str = ""
    embedding_model_spec: str | None = Field(default=None, min_length=1, max_length=512)


class KnowledgeBaseResponse(BaseModel):
    """知识库基础信息。"""

    kb_id: str
    name: str
    description: str
    status: str
    is_managed: bool = False
    settings: dict[str, Any] = Field(default_factory=dict)
    embedding_model_spec: str | None = None


class KnowledgeFileResponse(BaseModel):
    """知识文件解析信息。"""

    file_id: str
    kb_id: str
    folder_id: str | None = None
    original_file_name: str
    original_object_name: str
    markdown_object_name: str | None
    content_type: str
    file_size: int
    status: str
    error_message: str | None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class KnowledgeUploadResponse(KnowledgeFileResponse):
    task_id: str | None


class KnowledgeSearchRequest(BaseModel):
    """知识库检索请求。"""

    kb_id: str = Field(min_length=1, max_length=128)
    query: str = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100)


class KnowledgeDeleteRequest(BaseModel):
    """知识记录删除请求。"""

    kb_id: str = Field(min_length=1, max_length=128)
    record_ids: list[str] = Field(min_length=1)


class KnowledgeBaseDeleteResponse(BaseModel):
    """知识库删除结果。"""

    kb_id: str
    deleted_file_count: int


class KnowledgeFileDeleteResponse(BaseModel):
    """知识文件删除结果。"""

    file_id: str


class KnowledgeFileMarkdownResponse(BaseModel):
    """知识文件解析产物。"""

    file_id: str
    revision: int
    generation: str | None = None
    file_name: str | None = None
    markdown: str


class KnowledgeRevision(BaseModel):
    expected_revision: int = Field(ge=0)


class KnowledgeMarkdownUpdate(KnowledgeRevision):
    markdown: str = Field(min_length=1)


class MoveDocument(BaseModel):
    new_parent_id: str | None


class Action(BaseModel):
    file_ids: list[str] = Field(default_factory=list, max_length=1000)
    params: Processing | None = None


class Reset(BaseModel):
    expected_revision: int | None = Field(None, ge=0)
    params: Processing = Field(default_factory=Processing)


class Edit(KnowledgeRevision):
    content: str = Field(min_length=1, max_length=10_000_000)


class KnowledgeSource(BaseModel):
    start_char_pos: int | None = None
    end_char_pos: int | None = None
    chunk_index: int | None = None
    revision: int
    generation: str
    start_line: int | None = None
    end_line: int | None = None


class ExtractorOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_spec: str = Field(min_length=1)
    schema_text: str = Field("", alias="schema", max_length=16000)
    concurrency_count: int = Field(1, ge=1, le=1000)
    timeout_seconds: float = Field(60, gt=0, le=600, strict=True)
    model_params: dict = Field(default_factory=dict)


class KnowledgeGraphNode(BaseModel):
    """知识图谱实体节点。"""

    entity_id: str
    name: str
    type: str
    description: str
    file_id: str
    source: KnowledgeSource | None = None


class KnowledgeGraphEdge(BaseModel):
    """知识图谱关系边。"""

    relation_id: str
    file_id: str | None = None
    source: KnowledgeSource | None = None
    source_entity_id: str
    target_entity_id: str
    type: str


class KnowledgeGraphResponse(BaseModel):
    """知识库全量图谱。"""

    kb_id: str
    nodes: list[KnowledgeGraphNode]
    edges: list[KnowledgeGraphEdge]
    entity_count: int
    relation_count: int


class KnowledgeEntitySearchRequest(BaseModel):
    """实体向量检索请求。"""

    query: str = Field(min_length=1)
    limit: int = Field(default=20, ge=1, le=100)


class KnowledgeEntitySearchHit(BaseModel):
    """实体检索命中。"""

    entity_id: str
    name: str
    type: str
    description: str
    file_id: str
    similarity: float


class KnowledgeEntitySearchResponse(BaseModel):
    """实体向量检索结果。"""

    kb_id: str
    hits: list[KnowledgeEntitySearchHit]


class KnowledgeChatRequest(BaseModel):
    """知识库问答请求。"""

    query: str = Field(min_length=1, max_length=2000)
    limit: int | None = Field(default=None, ge=1, le=20)


class KnowledgeHighlight(BaseModel):
    text: str
    matched: bool


class KnowledgeCitation(BaseModel):
    """问答引用来源。"""

    file_id: str
    file_name: str
    chunk_id: str
    excerpt: str
    source: KnowledgeSource | None = None


class KnowledgeChatResponse(BaseModel):
    """知识库问答结果。"""

    kb_id: str
    answer: str
    citations: list[KnowledgeCitation]


class KnowledgeFileChunk(BaseModel):
    """知识文件中的单个已入库分块。"""

    chunk_id: str
    chunk_index: int
    content: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: KnowledgeSource | None = None


class KnowledgeFileChunksResponse(BaseModel):
    """知识文件的分块只读分页结果。"""

    file_id: str
    chunks: list[KnowledgeFileChunk]
    has_more: bool


class KnowledgeChunkSearchRequest(BaseModel):
    """知识库分块检索请求。"""

    query: str = Field(min_length=1, max_length=2000)
    limit: int | None = Field(default=None, ge=1, le=50)
    min_score: float | None = Field(default=None, ge=-1, le=1)
    options: KnowledgeSearchOptions | None = None


class KnowledgeChunkHit(BaseModel):
    """知识库分块检索命中。"""

    graph_score: float | None = None
    fusion_score: float | None = None
    fusion_sources: list[str] = Field(default_factory=list)

    chunk_id: str
    chunk_index: int
    file_id: str
    file_name: str
    content: str
    score: float | None = None
    rerank_score: float | None = None
    retrieval_rank: int | None = None
    rerank_rank: int | None = None
    source: KnowledgeSource | None = None
    score_type: Literal["cosine", "bm25", "hybrid", "fusion", "external"] = "cosine"
    highlights: list[KnowledgeHighlight] = Field(default_factory=list)


class KnowledgeChunkSearchResponse(BaseModel):
    """知识库分块检索结果。"""

    kb_id: str
    hits: list[KnowledgeChunkHit]
    rerank: dict[str, Any] | None = None
    embedding_model_spec: str
    embedding_dimension: int


class KnowledgeTaskCreate(BaseModel):
    params: Processing = Field(default_factory=Processing)
    operation: Literal["parse", "index", "extract", "delete"]
    file_ids: list[str] = Field(min_length=1, max_length=500)


class Generate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(default="自动生成评估数据集", min_length=1, max_length=100)
    description: str = ""
    count: int = Field(10, ge=1, le=100)
    neighbors_count: int = Field(1, ge=0, le=10)
    concurrency_count: int = Field(10, ge=1, le=20)
    llm_model_spec: str = Field(min_length=1)
    generation_mode: Literal["vector", "graph_enhanced"] = "vector"
    graph_expand_top_k: int = Field(1, ge=1, le=3)


class Run(BaseModel):
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True)
    dataset_id: str = Field(min_length=1)
    name: str | None = Field(None, min_length=1, max_length=100)
    retrieval_config: dict = Field(default_factory=dict, alias="model_config")


class KnowledgeEvaluationSample(BaseModel):
    query_id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=2000)
    split: Literal["validation", "test"] = "validation"
    relevant_chunk_ids: list[str] = Field(min_length=1)


class KnowledgeEvaluationCreate(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=255)
    dataset_version: str = Field(default="1", min_length=1)
    corpus_version: str = Field(default="1", min_length=1)
    ks: list[int] = Field(default_factory=lambda: [3, 5, 8], min_length=1, max_length=10)
    samples: list[KnowledgeEvaluationSample] = Field(min_length=1, max_length=200)
