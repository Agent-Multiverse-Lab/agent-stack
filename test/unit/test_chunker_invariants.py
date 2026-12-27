"""Offline contracts for the real chunkers, independent of application startup."""

from __future__ import annotations

import importlib
import logging
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from test import PROJECT_ROOT


def _load_chunker_modules():
    packages = {}
    for name in (
        "backend",
        "backend.services",
        "backend.infrastructure",
        "backend.services.knowledge_service",
        "backend.services.knowledge_service.flow",
        "backend.services.knowledge_service.flow.chunker",
        "backend.services.knowledge_service.flow.chunker.title_chunker",
    ):
        module = types.ModuleType(name)
        module.__path__ = [str(PROJECT_ROOT.joinpath(*name.split(".")))]
        packages[name] = module
    utils = types.ModuleType("backend.infrastructure.observability")
    utils.logger = logging.getLogger("chunker-invariants")
    packages["backend.infrastructure.observability"] = utils
    # Only package initializers/logger are replaced. Algorithms, dataclasses and
    # tiktoken are real; sys.modules is restored after loading the isolated graph.
    with patch.dict(sys.modules):
        for name in list(sys.modules):
            if name == "backend" or name.startswith("backend."):
                del sys.modules[name]
        sys.modules.update(packages)
        return types.SimpleNamespace(
            flow=importlib.import_module("backend.services.knowledge_service.flow.types"),
            common=importlib.import_module("backend.services.knowledge_service.flow.chunker.common"),
            token=importlib.import_module("backend.services.knowledge_service.flow.chunker.token_chunker"),
            group=importlib.import_module("backend.services.knowledge_service.flow.chunker.title_chunker.group_chunker"),
            hierarchy=importlib.import_module("backend.services.knowledge_service.flow.chunker.title_chunker.hierarchy_chunker"),
        )


MODULES = _load_chunker_modules()
UNICODE_SAMPLES = (
    "",
    "ASCII\t spaces\nline\r\nend",
    "甲乙丙丁中文标点。",
    "e\u0301 café Ελληνικά",
    "👩🏽\u200d💻🙂𠮷終",
    "中A🙂\n𠀀é尾",
)
BUDGETS = (1, 2, 3, 4, 7)


class ChunkerInvariantsTest(unittest.TestCase):
    def setUp(self):
        offline = patch.object(MODULES.common, "_token_encoder", return_value=None)
        offline.start()
        self.addCleanup(offline.stop)

    def chunkers(self, budget=4):
        return (
            ("token", MODULES.token.TokenChunker(chunk_token_size=budget).chunk),
            ("group", MODULES.group.GroupTitleChunker(chunk_token_size=budget).invoke),
            ("hierarchy", MODULES.hierarchy.HierarchyTitleChunker(chunk_token_size=budget).invoke),
        )

    def document(self, blocks=(), **kwargs):
        return MODULES.flow.ParsedDocument(name="fixture.txt", suffix=".txt", blocks=list(blocks), **kwargs)

    def assert_lossless_splits(self):
        for text in UNICODE_SAMPLES:
            for budget in BUDGETS:
                with self.subTest(text=text, budget=budget):
                    parts = MODULES.common.split_text_fixed(text, budget)
                    self.assertEqual(text, "".join(parts))
                    self.assertTrue(all(parts))
                    for part in parts:
                        self.assertEqual(part, part.encode("utf-8").decode("utf-8", errors="strict"))
                    if text:
                        self.assertLessEqual(len(parts), len(text))
                    else:
                        self.assertEqual([], parts)

    def test_offline_unicode_splits_are_lossless_at_tiny_budgets(self):
        self.assert_lossless_splits()

    def test_encoded_unicode_splits_preserve_codepoints_at_tiny_budgets(self):
        # A real local tiktoken encoding with one token per byte forces token
        # boundaries inside UTF-8 codepoints without downloading any vocabulary.
        encoder = MODULES.common.tiktoken.Encoding(
            name="chunker-test-byte-vocabulary",
            pat_str=r"(?s).+",
            mergeable_ranks={bytes([value]): value for value in range(256)},
            special_tokens={},
        )
        with patch.object(MODULES.common, "_token_encoder", return_value=encoder):
            self.assert_lossless_splits()

    def test_nonpositive_token_budgets_are_rejected(self):
        for budget in (0, -1, -128):
            with self.subTest(budget=budget):
                with self.assertRaises(ValueError):
                    MODULES.common.split_text_fixed("文字", budget)
                with self.assertRaises(ValueError):
                    MODULES.token.TokenChunker(chunk_token_size=budget)

    def test_empty_documents_produce_no_chunks(self):
        for name, chunk in self.chunkers():
            with self.subTest(strategy=name):
                self.assertEqual([], chunk(self.document()))
                self.assertEqual([], chunk(self.document(json_result=[])))

    def test_table_and_image_remain_atomic_in_document_order(self):
        block = MODULES.flow.DocumentBlock
        table = "|key|value|\n|---|---|\n|alpha|beta|"
        image = "![caption](image.png)"
        document = self.document(
            [
                block("pre"),
                block(table, kind="table", metadata={"page": 7}),
                block("mid"),
                block(image, kind="image", metadata={"asset": "figure"}),
                block("post"),
            ],
            metadata={"document_id": "media"},
        )
        expected = [("text", "pre"), ("table", table), ("text", "mid"), ("image", image), ("text", "post")]
        for name, chunk in self.chunkers(budget=2):
            with self.subTest(strategy=name):
                chunks = chunk(document)
                self.assertEqual(expected, [(item.kind, item.text) for item in chunks])
                self.assertEqual(7, chunks[1].metadata["page"])
                self.assertEqual("figure", chunks[3].metadata["asset"])
                self.assertNotIn("page", chunks[3].metadata)
                self.assertTrue(all(item.metadata["document_id"] == "media" for item in chunks))

    def test_media_inherit_heading_path_without_splitting_the_payload(self):
        block = MODULES.flow.DocumentBlock
        table, image = "|" + "单元格" * 20 + "|", "![" + "图片说明" * 20 + "](image.png)"
        document = self.document([block("Section", kind="title", heading_level=1), block(table, kind="table"), block(image, kind="image")])
        for strategy in (MODULES.group.GroupTitleChunker, MODULES.hierarchy.HierarchyTitleChunker):
            with self.subTest(strategy=strategy.__name__):
                chunks = strategy(chunk_token_size=2).invoke(document)
                media = [item for item in chunks if item.kind in {"table", "image"}]
                self.assertEqual(["table", "image"], [item.kind for item in media])
                for item, payload in zip(media, (table, image), strict=True):
                    self.assertEqual(["Section"], item.metadata["heading_path"])
                    self.assertTrue(item.text.endswith(payload))
                    self.assertEqual(1, item.text.count(payload))

    def test_each_chunk_reports_only_its_actual_source_blocks(self):
        block = MODULES.flow.DocumentBlock
        first, second = {"page": 7, "source": "first"}, {"page": 9, "source": "second"}
        document = self.document([block("甲乙", metadata=first), block("丙丁", metadata=second)])
        for budget, expected_text, expected_metadata in (
            (2, ["甲乙", "\n丙", "丁"], [[first], [second], [second]]),
            (4, ["甲乙\n丙", "丁"], [[first, second], [second]]),
        ):
            for name, chunk in self.chunkers(budget):
                with self.subTest(strategy=name, budget=budget):
                    chunks = chunk(document)
                    self.assertEqual(expected_text, [item.text for item in chunks])
                    self.assertEqual(expected_metadata, [item.metadata["block_metadata"] for item in chunks])
                    self.assertTrue(all("page" not in item.metadata for item in chunks))
        self.assertEqual(first, document.blocks[0].metadata)
        self.assertEqual(second, document.blocks[1].metadata)

    def test_source_without_page_does_not_gain_a_fabricated_page(self):
        block = MODULES.flow.DocumentBlock
        document = self.document([block("甲乙", metadata={"source": "text"}), block("丙丁")])
        for name, chunk in self.chunkers(budget=4):
            with self.subTest(strategy=name):
                chunks = chunk(document)
                self.assertEqual(["甲乙\n丙", "丁"], [item.text for item in chunks])
                self.assertEqual([{"source": "text"}], chunks[0].metadata["block_metadata"])
                self.assertNotIn("block_metadata", chunks[1].metadata)
                for item in chunks:
                    self.assertNotIn("page", item.metadata)
                    self.assertTrue(all("page" not in source for source in item.metadata.get("block_metadata", [])))

    def test_absent_and_unmatched_outlines_keep_existing_heading_fallback(self):
        block = MODULES.flow.DocumentBlock
        blocks = [block("First", kind="title", heading_level=1), block("body one"), block("Second", kind="title", heading_level=1), block("body two")]
        for outlines in ([], [("Unmatched bookmark", 0, 0)]):
            document = self.document(blocks, outlines=outlines)
            for strategy in (MODULES.group.GroupTitleChunker, MODULES.hierarchy.HierarchyTitleChunker):
                with self.subTest(strategy=strategy.__name__, outlines=outlines):
                    chunks = strategy(chunk_token_size=128).invoke(document)
                    self.assertEqual([["First"], ["Second"]], [item.metadata["heading_path"] for item in chunks])
                    self.assertEqual(["First\nbody one", "Second\nbody two"], [item.text for item in chunks])

    def test_documents_without_headings_fall_back_to_fixed_splitting(self):
        block = MODULES.flow.DocumentBlock
        document = self.document([block("甲乙"), block("丙丁")])
        for strategy in (MODULES.group.GroupTitleChunker, MODULES.hierarchy.HierarchyTitleChunker):
            with self.subTest(strategy=strategy.__name__):
                chunks = strategy(chunk_token_size=2).invoke(document)
                self.assertEqual(["甲乙", "\n丙", "丁"], [item.text for item in chunks])
                self.assertTrue(all(item.metadata["heading_path"] == [] for item in chunks))

    def test_strategy_errors_propagate_without_silent_fallback(self):
        for strategy in (MODULES.group.GroupTitleChunker, MODULES.hierarchy.HierarchyTitleChunker):
            with self.subTest(strategy=strategy.__name__):
                failure = RuntimeError("chunk processing failed")
                with patch.object(strategy, "build_chunks", side_effect=failure):
                    with self.assertRaises(RuntimeError) as raised:
                        strategy().invoke(self.document([MODULES.flow.DocumentBlock("body")]))
                self.assertIs(failure, raised.exception)


class TokenizerCacheInvariantsTest(unittest.TestCase):
    def setUp(self):
        MODULES.common._token_encoder.cache_clear()
        self.addCleanup(MODULES.common._token_encoder.cache_clear)

    def test_missing_cache_never_calls_the_online_encoder_loader(self):
        with (
            patch.object(Path, "is_file", return_value=False),
            patch.object(Path, "read_bytes", side_effect=AssertionError("missing cache must not be read")),
            patch.object(MODULES.common.tiktoken, "get_encoding", side_effect=AssertionError("online loader called")) as loader,
        ):
            self.assertEqual(["甲", "乙"], MODULES.common.split_text_fixed("甲乙", 1))
            self.assertEqual(2, MODULES.common.count_tokens("甲乙"))
            loader.assert_not_called()

    def test_corrupt_cache_never_calls_the_online_encoder_loader(self):
        with (
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "read_bytes", return_value=b"corrupt tokenizer cache") as read,
            patch.object(MODULES.common.tiktoken, "get_encoding", side_effect=AssertionError("online loader called")) as loader,
        ):
            self.assertEqual(["甲", "乙"], MODULES.common.split_text_fixed("甲乙", 1))
            self.assertEqual(2, MODULES.common.count_tokens("甲乙"))
            read.assert_called_once()
            loader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
