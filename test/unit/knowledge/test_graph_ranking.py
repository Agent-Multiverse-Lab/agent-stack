"""在内存中执行图谱召回，区分当前代次、过期种子和不连通证据。"""

import pytest

from backend.infrastructure.database.models import KnowledgeChunk, KnowledgeFile
from backend.services.knowledge_service.graph.build import entity_key, rank
from backend.services.knowledge_service.schemas import RetrievalSettings


@pytest.fixture
def network():
    file = KnowledgeFile(file_id="f", index_generation="current", markdown_revision=7, original_file_name="路线.md")
    a, b, c, d = [{"text": name, "label": "站点"} for name in "ABCD"]
    # A—B—C，D 独立。每个分块代表一个站点，边证据置于共同的路线分块。
    rows = []
    for index, node in enumerate([a, b, c, d], start=1):
        chunk = KnowledgeChunk(chunk_id=node["text"], chunk_index=index, content=node["text"], location={"start_line": index, "end_line": index}, extraction={"entities": [node]})
        rows.append((chunk, file))
    edges = [{"source": a, "target": b, "label": "相邻"}, {"source": b, "target": c, "label": "相邻"}]
    route = KnowledgeChunk(chunk_id="route", chunk_index=5, content="A-B-C", location={}, extraction={"entities": [a, b, c], "relations": edges})
    rows.append((route, file))
    return rows, entity_key(a)


@pytest.mark.parametrize(("hops", "expected"), [(1, {"A", "B", "route"}), (2, {"A", "B", "C", "route"})])
def test_entity_seed_only_reaches_nearby_chunks_and_preserves_source(network, hops, expected):
    rows, start = network
    seeds = [{"id": "current:" + start, "distance": 1.0}]
    hits = rank(rows, seeds, [], RetrievalSettings(graph_hops=hops))

    assert {hit["id"] for hit in hits} == expected
    assert all(hit["graph_score"] > 0 for hit in hits)
    station = next(hit for hit in hits if hit["id"] == "B")
    assert station["source"] == {"revision": 7, "generation": "current", "start_line": 2, "end_line": 2}
    assert station["entity"]["metadata"]["file_name"] == "路线.md"


def test_obsolete_or_nonpositive_seeds_cannot_create_graph_hits(network):
    rows, start = network
    seeds = [{"id": "old:" + start, "distance": 1.0}, {"id": "current:" + start, "distance": -0.1}]
    assert rank(rows, seeds, [{"id": "D", "distance": 0}], RetrievalSettings()) == []


def test_text_hit_can_seed_an_isolated_component_even_without_entity_matches(network):
    rows, _ = network
    hits = rank(rows, [], [{"id": "D", "distance": 0.8}], RetrievalSettings())
    assert [item["id"] for item in hits] == ["D"]
