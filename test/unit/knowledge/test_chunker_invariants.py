"""固定分块、标题分块以及本地分词缓存的行为。"""

import hashlib
import os

import pytest
import tiktoken

from backend.services.knowledge_service.flow.chunker import GroupTitleChunker, TitleChunker, TokenChunker, common
from backend.services.knowledge_service.flow.chunker.title_chunker.common import BODY_LEVEL
from backend.services.knowledge_service.flow.types import DocumentBlock, ParsedDocument


@pytest.fixture(autouse=True)
def tokenizer_cache(tmp_path):
    previous = os.environ.get("TIKTOKEN_CACHE_DIR")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(tmp_path)
    common._token_encoder.cache_clear()
    try:
        yield tmp_path
    finally:
        common._token_encoder.cache_clear()
        if previous is None:
            del os.environ["TIKTOKEN_CACHE_DIR"]
        else:
            os.environ["TIKTOKEN_CACHE_DIR"] = previous


def test_missing_and_corrupt_vocabularies_use_offline_tokens(tokenizer_cache, subtests):
    cache = tokenizer_cache / hashlib.sha1(common._CL100K_BASE_URL.encode()).hexdigest()
    for content in (None, b"corrupt tokenizer cache"):
        with subtests.test(content=content):
            if content is not None:
                cache.write_bytes(content)
            common._token_encoder.cache_clear()
            assert common._token_encoder() is None
            assert common.split_text_fixed("甲乙", 1) == ["甲", "乙"]
            assert common.count_tokens("甲乙") == 2
            assert (cache.read_bytes() if cache.exists() else None) == content


def test_tiny_budgets_keep_unicode_intact_with_offline_and_byte_tokens(subtests):
    # 每字节一个 token，确保切分边界会落在多字节字符内部。
    encoder = tiktoken.Encoding(
        name="byte-vocabulary", pat_str=r"(?s).+",
        mergeable_ranks={bytes([value]): value for value in range(256)}, special_tokens={},
    )
    for text in (
        "", "ASCII\t spaces\nline\r\nend", "甲乙丙丁中文标点。",
        "e\u0301 café Ελληνικά", "👩🏽\u200d💻🙂𠮷終", "中A🙂\n𠀀é尾",
    ):
        for budget in (1, 2, 3, 4, 7):
            with subtests.test(text=text, budget=budget):
                offline = common.split_text_fixed(text, budget)
                encoded = common._split_encoded_tokens(encoder, encoder.encode(text), budget)
                for parts in (offline, encoded):
                    assert all(parts)
                    assert "".join(parts) == text
                assert all(common.count_tokens(part) <= budget for part in offline)
                assert all(len(part) == 1 or len(part.encode()) <= budget for part in encoded)


def test_nonpositive_token_budgets_are_rejected():
    for budget in (0, -1, -128):
        with pytest.raises(ValueError):
            common.split_text_fixed("文字", budget)
        with pytest.raises(ValueError):
            TokenChunker(chunk_token_size=budget)


def _document(*blocks, **kwargs):
    return ParsedDocument(name="book.pdf", suffix=".pdf", blocks=list(blocks), **kwargs)


def _chunkers(budget):
    return (
        TokenChunker(chunk_token_size=budget),
        TitleChunker(method="group", chunk_token_size=budget),
        TitleChunker(method="hierarchy", chunk_token_size=budget),
    )


def test_empty_documents_produce_no_chunks():
    for chunker in _chunkers(4):
        assert chunker.chunk(_document()) == []
        assert chunker.chunk(_document(json_result=[])) == []


def test_tables_and_images_keep_order_content_and_metadata():
    table = "|key|value|\n|---|---|\n|alpha|beta|"
    image = "![caption](image.png)"
    document = _document(
        DocumentBlock("pre"),
        DocumentBlock(table, kind="table", metadata={"page": 7}),
        DocumentBlock("mid"),
        DocumentBlock(image, kind="image", metadata={"asset": "figure"}),
        DocumentBlock("post"),
        metadata={"document_id": "media"},
    )
    for chunker in _chunkers(2):
        chunks = chunker.chunk(document)
        assert [(item.kind, item.text) for item in chunks] == [
            ("text", "pre"), ("table", table), ("text", "mid"), ("image", image), ("text", "post"),
        ]
        assert chunks[1].metadata["page"] == 7
        assert chunks[3].metadata["asset"] == "figure"
        assert "page" not in chunks[3].metadata
        assert all(item.metadata["document_id"] == "media" for item in chunks)


def test_media_inherit_the_heading_without_splitting_the_payload():
    table, image = "|" + "单元格" * 20 + "|", "![" + "图片说明" * 20 + "](image.png)"
    document = _document(
        DocumentBlock("Section", kind="title", heading_level=1),
        DocumentBlock(table, kind="table"), DocumentBlock(image, kind="image"),
    )
    for method in ("group", "hierarchy"):
        chunks = TitleChunker(method=method, chunk_token_size=2).chunk(document)
        media = [item for item in chunks if item.kind in {"table", "image"}]
        assert [item.kind for item in media] == ["table", "image"]
        for item, payload in zip(media, (table, image), strict=True):
            assert item.metadata["heading_path"] == ["Section"]
            assert item.text.endswith(payload) and item.text.count(payload) == 1


def test_without_headings_fixed_splits_only_report_contributing_blocks(subtests):
    first, second = {"page": 7, "source": "first"}, {"page": 9, "source": "second"}
    for budget, left, right, texts, sources in (
        (2, first, second, ["甲乙", "\n丙", "丁"], [[first], [second], [second]]),
        (4, first, second, ["甲乙\n丙", "丁"], [[first, second], [second]]),
        (4, {"source": "text"}, {}, ["甲乙\n丙", "丁"], [[{"source": "text"}], None]),
    ):
        document = _document(DocumentBlock("甲乙", metadata=left.copy()), DocumentBlock("丙丁", metadata=right.copy()))
        for chunker in _chunkers(budget):
            with subtests.test(strategy=getattr(chunker, "method", "token"), budget=budget, left=left):
                chunks = chunker.chunk(document)
                assert [item.text for item in chunks] == texts
                assert [item.metadata.get("block_metadata") for item in chunks] == sources
                assert all("page" not in item.metadata for item in chunks)
                if isinstance(chunker, TitleChunker):
                    assert all(item.metadata["heading_path"] == [] for item in chunks)
                assert [block.metadata for block in document.blocks] == [left, right]


def test_title_strategies_propagate_invalid_unicode_errors():
    document = _document(DocumentBlock("正文\ud800"))
    for method in ("group", "hierarchy"):
        with pytest.raises(UnicodeEncodeError):
            TitleChunker(method=method).chunk(document)


def test_missing_or_unmatched_outline_uses_native_headings():
    for outlines in ([], [("Unmatched bookmark", 0, 0)]):
        document = _document(
            DocumentBlock("# First"), DocumentBlock("body one"),
            DocumentBlock("Second", kind="title", heading_level=1), DocumentBlock("body two"),
            outlines=outlines,
        )
        resolved = GroupTitleChunker().resolve_title_levels(document, document.blocks)
        assert resolved.source == "frequency"
        assert resolved.levels == [1, BODY_LEVEL, 1, BODY_LEVEL]
        for method in ("group", "hierarchy"):
            chunks = TitleChunker(method=method).chunk(document)
            assert [item.metadata["heading_path"] for item in chunks] == [["# First"], ["Second"]]
            assert [item.text for item in chunks] == ["# First\nbody one", "Second\nbody two"]


def test_chapter_paths_preserve_parts_and_ignore_chapter_references_in_body(subtests):
    chapters = _document(*(DocumentBlock(line) for line in ("第1章 总则", "第一章正文", "第2章 附则", "第二章正文")))
    part = "第一编 基础"
    book = _document(*(DocumentBlock(line) for line in (part, "第一章总则", "范围", "第二章定义", "术语")))
    paths = [[part, "第一章总则"], [part, "第二章定义"]]
    # “编”下没有直属正文，只有分组策略为它保留独立分块。
    for method, expected in (("group", [[part], *paths]), ("hierarchy", paths)):
        with subtests.test(method=method):
            chunks = TitleChunker(method=method, target_level=1).chunk(chapters)
            assert [item.metadata["heading_path"] for item in chunks] == [["第1章 总则"], ["第2章 附则"]]
            chunks = TitleChunker(method=method, target_level=2).chunk(book)
            assert [item.metadata["heading_path"] for item in chunks] == expected


def test_outline_preserves_depth_regardless_of_density():
    for count, depth in ((1, 2), (2, 1), (33, 2), (34, 2), (100, 2), (101, 0), (1000, 2)):
        document = _document(
            DocumentBlock("Scope"), *(DocumentBlock(f"ordinary body {i}") for i in range(count - 1)),
            outlines=[("Scope", depth, 0)],
        )
        resolved = GroupTitleChunker().resolve_title_levels(document, document.blocks)
        assert resolved.source == "outline"
        assert resolved.levels == [depth + 1] + [BODY_LEVEL] * (count - 1)


def test_outline_skips_media_and_matches_normalized_text_only_once():
    document = _document(
        DocumentBlock("Ａ B", kind="table"), DocumentBlock("Ａ B", kind="image"),
        DocumentBlock("  Ａ\u3000 B \t"), DocumentBlock("Ａ B"), outlines=[("Ａ B", 2, 0)],
    )
    resolved = GroupTitleChunker().resolve_title_levels(document, document.blocks)
    assert resolved.source == "outline"
    assert resolved.levels == [BODY_LEVEL, BODY_LEVEL, 3, BODY_LEVEL]


def test_pdf_outline_overrides_chapter_level_across_chunks():
    title = "第1章 总则"
    document = _document(
        json_result=[{"text": title}] + [{"text": f"ordinary body {i}"} for i in range(100)],
        outlines=[(title, 1, 0)],
    )
    for method in ("group", "hierarchy"):
        chunks = TitleChunker(method=method, target_level=2, chunk_token_size=128).chunk(document)
        assert len(chunks) > 1
        assert all(item.metadata["heading_path"] == [title] for item in chunks)
        assert all(item.metadata["heading_level"] == 2 for item in chunks)
        assert "ordinary body 0" in chunks[0].text
        assert "ordinary body 99" in chunks[-1].text
