"""知识库解析、访问范围、连接器与融合的本地契约测试。"""

import ipaddress
import os
from io import BytesIO
from zipfile import ZipFile

import pytest

from backend.infrastructure.database.models import KnowledgeBase
from backend.services.knowledge_service.access import Principal, normalize_share_config, permission
from backend.services.knowledge_service.chunking.dispatcher import chunk_markdown
from backend.services.knowledge_service.chunking.presets import CHUNK_PRESETS, resolve_chunk_processing_params
from backend.services.knowledge_service.connectors.feishu import FeishuKB
from backend.services.knowledge_service.connectors.notion import NotionKB
from backend.services.knowledge_service.factory import KnowledgeFactory
from backend.services.knowledge_service.graph.build import rrf
from backend.services.knowledge_service.parsing.artifacts import extract_markdown_archive
from backend.services.knowledge_service.url_fetcher import is_blocked_address
from backend.services.knowledge_service.url_validator import validate_url


# 语义预设由真实向量服务测试验证原文范围。
@pytest.mark.parametrize("preset", [key for key in CHUNK_PRESETS if key != "semantic"])
def test_presets_preserve_source(preset):
    source = "# Chapter 1\n\n第一条 保证信息完整。\n\nQ: What is A?\nA: Alpha.\n\n第二条 第二段信息。"
    config = resolve_chunk_processing_params(
        {"chunk_parser_config": {"chunk_token_num": 32}}, {"chunk_preset_id": "general"}, {"chunk_preset_id": preset},
    )
    chunks = chunk_markdown(source, "f", "example.md", config)
    assert chunks
    for row in chunks:
        assert row["content"].strip()
        assert 1 <= row["start_line"] <= row["end_line"] <= len(source.splitlines())
        assert 0 <= row["start_char_pos"] < row["end_char_pos"] <= len(source)


def test_scopes_and_role_ceiling():
    config = {"version": 2, "read_scope": {"access_level": "global"}, "manage_scope": {"access_level": "user", "user_uids": ["u"]}}
    base = KnowledgeBase(uid="owner", settings={"_share": normalize_share_config(config)})
    assert permission(Principal("u", "user", 4), base) == "read"
    assert permission(Principal("u", "admin", 4), base) == "manage"
    assert permission(Principal("other", "admin", 4), base) == "read"
    base.settings = {}
    assert permission(Principal("other", "admin", 4), base) is None
    assert permission(Principal("s", "superadmin", 4), base) == "manage"
    for scope in ({"access_level": "department", "department_ids": [True]}, {}, {"access_level": "user", "user_uids": []}):
        with pytest.raises(ValueError):
            normalize_share_config({"version": 2, "read_scope": scope})


def test_import_boundaries(tmp_path):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("../outside.md", "escape")
    with pytest.raises(ValueError):
        extract_markdown_archive(data, tmp_path)
    assert not validate_url("https://otherexample.org", ["example.org"])[0]
    assert validate_url("https://docs.example.org", ["example.org"])[0]
    assert is_blocked_address(ipaddress.ip_address("::ffff:127.0.0.1"))


def test_weighted_rrf():
    result = rrf([{"id": "a"}, {"id": "b"}], [{"id": "b", "graph_score": 1}], 1)
    assert [hit["id"] for hit in result] == ["b", "a"]
    assert result[0]["distance"] == pytest.approx(1 / 61 + 1 / 62)


def test_notion_filters_other_data_sources():
    provider = KnowledgeFactory.create("notion")
    assert isinstance(provider, NotionKB)
    belongs = provider._page_belongs_to_data_source
    assert belongs({"parent": {"data_source_id": "AB-CD"}}, "abcd")
    assert belongs({"parent": {"database_id": "ab-cd"}}, "abcd")
    assert not belongs({"parent": {"data_source_id": "other", "database_id": "abcd"}}, "abcd")
    assert not belongs({}, "abcd")


def test_feishu_checks_space_on_read():
    provider = KnowledgeFactory.create("feishu")
    assert isinstance(provider, FeishuKB)
    node = {"space_id": "1", "obj_type": "docx", "obj_token": "Doc123"}
    assert provider._document_id_in_space(node, "1") == "Doc123"
    with pytest.raises(ValueError, match="不属于配置的飞书知识空间"):
        provider._document_id_in_space(node, "2")
    with pytest.raises(ValueError, match="快捷方式"):
        provider._document_id_in_space({**node, "node_type": "shortcut"}, "1")


@pytest.mark.skipif(os.getenv("RUN_KNOWLEDGE_OCR_TEST") != "1", reason="显式启用本机 ONNX 模型冒烟测试")
def test_rapidocr_onnx():
    from PIL import Image, ImageDraw, ImageFont

    from backend.services.knowledge_service.parsing.engines import get_engine

    img = Image.new("RGB", (590, 108), "white")
    ImageDraw.Draw(img).text((24, 16), "KNOWLEDGE 2026", fill="black", font=ImageFont.truetype("DejaVuSans.ttf", 48))
    assert "2026" in get_engine("rapid_ocr").process_image(img)


def test_chunk_config_rejects_unsafe_numeric_values_and_keeps_parser_options():
    from backend.services.knowledge_service.schemas import Processing

    params = {"delimiter": "--", "chunk_token_num": 500, "overlapped_percent": 20}
    assert Processing(chunk_parser_config=params).model_dump()["chunk_parser_config"] == params
    for value in (-1, True, 1e10):
        with pytest.raises(ValueError):
            Processing(chunk_parser_config={"chunk_token_num": value})
