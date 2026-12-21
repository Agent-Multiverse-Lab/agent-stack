"""知识库组织、处理设置与持久任务的 API 契约。"""

from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints
from typing_extensions import TypedDict

EntryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^/\\]+$")]


Preset = Literal["naive", "general", "qa", "book", "laws", "semantic", "separator"]


class ChunkParserConfig(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(extra="allow")
    chunk_token_num: Annotated[int, Field(strict=True, ge=1, le=65535)]
    overlapped_percent: Annotated[int, Field(strict=True, ge=0, le=99)]


class Processing(BaseModel):
    auto_index: bool = False
    chunk_preset_id: Preset | None = None
    chunk_parser_config: ChunkParserConfig = Field(default_factory=dict)
    ocr_engine: Literal["disable", "rapid_ocr", "deepseek_ocr", "mineru_ocr", "mineru_official", "paddleocr_vl_1_6", "paddleocr_pp_ocrv6", "paddleocr_pp_structure_v3"] | None = None
    html_text_only: bool = False
    tier: str | None = None
    ocr_mode: str | None = None
    page_range: str | None = None
    parser_method: Literal["plain", "ocr"] = "plain"


class RetrievalSettings(BaseModel):
    file_name: str = Field(default="", max_length=512)
    enable_graph: bool = False
    graph_weight: float = Field(default=1, ge=0, le=10)
    graph_entity_top_k: int = Field(10, ge=1, le=100)
    graph_triple_top_k: int = Field(10, ge=1, le=100)
    graph_max_nodes: int = Field(10000, ge=1, le=50000)
    ppr_damping: float = Field(0.85, gt=0, lt=1)
    bm25_top_k: int = Field(50, ge=1, le=4096)
    bm25_drop_ratio_search: float = Field(0, ge=0, lt=1)
    reranker_model: str | None = None
    include_distances: bool = True
    candidate_limit: int = Field(default=50, ge=1, le=200)
    graph_top_k: int = Field(default=20, ge=1, le=200)
    graph_hops: int = Field(default=2, ge=1, le=5)
    search_mode: Literal["vector", "keyword", "hybrid"] = "vector"
    vector_weight: float = Field(default=0.7, ge=0, le=1)
    bm25_weight: float = Field(default=0.3, ge=0, le=1)
    required_terms: str = Field(default="", max_length=500)
    excluded_terms: str = Field(default="", max_length=500)
    exact_phrase: str = Field(default="", max_length=500)
    highlight_results: bool = True
    rerank: bool = True
    min_score: float | None = Field(default=None, ge=-1, le=1)


class KnowledgeSettings(RetrievalSettings, Processing):
    llm_model_spec: str | None = None
    kb_type: Literal["milvus", "dify", "feishu", "notion"] = "milvus"
    chunker: Literal["title", "token"] = "title"
    title_method: Literal["hierarchy", "group"] = "hierarchy"
    target_level: int = Field(default=3, ge=1, le=6)
    chunk_token_size: int = Field(default=512, ge=32, le=8192)
    embedding_model_spec: str | None = None
    top_k: int = Field(default=8, ge=1, le=100)


class KnowledgeBaseUpdate(BaseModel):
    settings_revision: int | None = Field(default=None, ge=0)
    name: EntryName
    description: str = Field(default="", max_length=10000)
    settings: KnowledgeSettings


class KnowledgeFolderCreate(BaseModel):
    name: EntryName = Field(validation_alias=AliasChoices("name", "folder_name"))
    parent_id: str | None = None


class KnowledgeFileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=512)
    folder_id: str | None = None


class KnowledgeTaskCreate(BaseModel):
    params: Processing = Field(default_factory=Processing)
    operation: Literal["parse", "index", "extract", "delete"]
    file_ids: list[str] = Field(min_length=1, max_length=500)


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
