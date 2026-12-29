"""图谱抽取的 JSON 解析、实体去重与来源选择。"""

from backend.services.knowledge_service.graph import GraphEntity, GraphExtractionResult, GraphExtractor, GraphRelation
from backend.services.knowledge_service.operations import _ExtractedGraph


def test_parse_json_accepts_fenced_graph_and_plain_entity_list():
    fenced = (
        "```json\n"
        '{"entities": [{"name": "DeepSeek", "type": "组织"}],'
        ' "relations": [{"source": "DeepSeek", "target": "V4", "type": "发布"}]}\n```'
    )
    assert GraphExtractor._parse_json_result(fenced) == GraphExtractionResult(
        entities=[GraphEntity(name="DeepSeek", type="组织")],
        relations=[GraphRelation(source="DeepSeek", target="V4", type="发布")],
    )
    assert GraphExtractor._parse_json_result('[{"name": "Milvus", "type": "技术"}]') == GraphExtractionResult(
        entities=[GraphEntity(name="Milvus", type="技术")],
    )


def test_file_graph_retains_first_evidence_for_each_entity_and_directed_relation():
    graph = _ExtractedGraph()
    first, tail = {"chunk_index": 0}, {"chunk_index": 64}
    org = GraphEntity(name="OpenAI")
    model = GraphEntity(name="GPT")
    published = GraphRelation(source="OpenAI", target="GPT", type="发布")
    graph.add(GraphExtractionResult(entities=[org], relations=[published]), first)
    graph.add(GraphExtractionResult(
        entities=[GraphEntity(name=" openai "), model],
        relations=[published, GraphRelation(source="GPT", target="gpt", type="重复")],
    ), tail)
    graph.add(GraphExtractionResult(
        entities=[org, model],
        relations=[published, GraphRelation(source="GPT", target="OpenAI", type="属于")],
    ), {"chunk_index": 65})

    assert graph.entities == {"openai": (org, first), "gpt": (model, tail)}
    assert graph.relations == {
        ("openai", "gpt", "发布"): tail,
        ("gpt", "openai", "属于"): {"chunk_index": 65},
    }
