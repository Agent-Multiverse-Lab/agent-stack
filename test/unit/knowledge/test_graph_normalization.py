"""图谱抽取结果的引用解析、去重与字段长度边界。"""

import pytest

from backend.services.knowledge_service.graph.normalize import normalize_extraction_result


def test_aliases_and_inline_endpoints_share_merged_attributes():
    raw = {
        "entities": [
            {"id": "s1", "text": "Terra One", "label": "卫星", "attributes": [{"text": "低轨"}]},
            {"id": "s2", "text": " terra   ONE ", "label": "卫星", "attributes": [{"text": "低轨"}, {"text": " "}, {"text": "光学"}]},
            {"text": "Terra One", "label": "项目"},
        ],
        "relations": [
            {"source": "s2", "target": {"text": "极地"}, "text": "观测"},
            {"source": "s1", "target": "极地", "text": "重复观测"},
            {"source": "极地", "target": "s1", "text": "被观测"},
        ],
    }

    graph = normalize_extraction_result(raw, "llm")

    satellite = {"text": "Terra One", "label": "卫星", "attributes": [{"text": "低轨", "label": "Attribute"}, {"text": "光学", "label": "Attribute"}]}
    region = {"text": "极地", "label": "Entity", "attributes": []}
    assert graph["entities"] == [satellite, {"text": "Terra One", "label": "项目", "attributes": []}, region]
    assert graph["relations"] == [
        {"source": satellite, "target": region, "text": "观测", "label": "RELATED_TO"},
        {"source": region, "target": satellite, "text": "被观测", "label": "RELATED_TO"},
    ]
    assert graph["metadata"] == {"extractor_type": "llm", "schema_version": 1}


@pytest.mark.parametrize("invalid", [{"text": "山" * 513}, {"text": "站点", "label": "类" * 129}, {"text": "İ" * 257}])
def test_oversize_entity_is_counted_once_and_only_affected_edges_are_dropped(invalid):
    # İ 转为小写后会扩展为两个码点，原文和规范名均须满足列宽限制。
    raw = {
        "entities": [{"id": "a", "text": "甲" * 512, "label": "类" * 128}, {"text": "乙"}, {"id": "bad", **invalid}],
        "relations": [
            {"source": "bad", "target": "乙", "text": "起点溢出"},
            {"source": "a", "target": invalid, "text": "终点溢出"},
            {"source": "a", "target": "乙", "text": "类型溢出", "label": "边" * 257},
            {"source": "a", "target": "乙", "text": "保留", "label": "边" * 256},
        ],
        "metadata": {"page": 4},
    }

    graph = normalize_extraction_result(raw, "llm")

    assert [item["text"] for item in graph["entities"]] == ["甲" * 512, "乙"]
    assert [edge["text"] for edge in graph["relations"]] == ["保留"]
    assert graph["metadata"] == {"page": 4, "extractor_type": "llm", "schema_version": 1, "dropped_entities": 1, "dropped_relations": 3}


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        (["not an object"], "必须是对象"),
        ({"entities": [{"text": "甲", "attributes": ["错"]}]}, r"entities\[0\].attributes 元素必须是对象"),
        ({"relations": [{"source": {"text": "甲"}, "target": "missing", "text": "引用"}]}, r"relations\[0\].target=missing"),
        ({"relations": [{"source": {"text": "甲"}, "target": {"text": "乙"}, "text": " "}]}, "text 不能为空"),
    ],
)
def test_structural_errors_reject_the_chunk(raw, error):
    with pytest.raises(ValueError, match=error):
        normalize_extraction_result(raw, "llm")
