"""检索测试、问答、评估和智能体共用的文本检索约束。"""

import json
import re

from backend.services.knowledge_service.schemas import RetrievalSettings


def validate_retrieval(settings: RetrievalSettings) -> None:
    if settings.search_mode == "hybrid" and settings.vector_weight + settings.bm25_weight == 0:
        raise ValueError("混合检索至少需要一个正权重")
    if len(settings.required_terms.split()) + len(settings.excluded_terms.split()) > 64:
        raise ValueError("必含词和排除词合计不能超过 64 个")


def apply_score_policy(hits: list[dict], mode: str, min_score: float | None) -> list[dict]:
    """最低相似度只适用于向量检索，BM25 和混合分数使用各自的量纲。"""
    if mode == "vector" and min_score is not None:
        hits = [hit for hit in hits if hit.get("distance") is not None and hit["distance"] >= min_score]
    score_type = {"vector": "cosine", "keyword": "bm25", "hybrid": "hybrid"}[mode]
    return [{**hit, "score_type": score_type} for hit in hits]


def text_filter(settings: RetrievalSettings, file_ids: list[str] | None) -> str:
    """同一表达式用于两路召回。文件标识已在业务库核对。"""
    clauses = []
    if file_ids is not None:
        clauses.append(f"file_id in {json.dumps(file_ids, ensure_ascii=False)}")
    for terms, prefix in ((settings.required_terms, ""), (settings.excluded_terms, "not ")):
        for term in terms.split():
            clauses.append(f"{prefix}TEXT_MATCH(chunk, {json.dumps(term, ensure_ascii=False)})")
    if phrase := settings.exact_phrase.strip():
        clauses.append(f"PHRASE_MATCH(chunk, {json.dumps(phrase, ensure_ascii=False)}, 0)")
    return " and ".join(clauses)


def highlights(content: str, query: str, settings: RetrievalSettings) -> list[dict]:
    """Milvus 2.6 不返回词项偏移。只在命中正文内标记字面匹配，保留原字符。"""
    if not settings.highlight_results:
        return []
    terms = set(settings.required_terms.split())
    if phrase := settings.exact_phrase.strip():
        terms.add(phrase)
    if settings.search_mode != "vector":
        terms.update(query.split()[:64])
    if not terms:
        return [{"text": content, "matched": False}]
    pattern = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    parts = []
    start = 0
    for match in re.finditer(pattern, content, flags=re.IGNORECASE):
        if match.start() > start:
            parts.append({"text": content[start:match.start()], "matched": False})
        parts.append({"text": match.group(), "matched": True})
        start = match.end()
    if start < len(content):
        parts.append({"text": content[start:], "matched": False})
    return parts


def source_for(file, metadata: dict) -> dict:
    start, end = metadata.get("start_line"), metadata.get("end_line")
    if not (isinstance(start, int) and isinstance(end, int) and 0 < start <= end):
        start = end = None
    return {
        **{key: metadata[key] for key in ("start_char_pos", "end_char_pos") if metadata.get(key) is not None},
        "revision": file.markdown_revision,
        "generation": file.index_generation or file.file_id,
        "start_line": start,
        "end_line": end,
    }
