"""PDF outline contracts for the real title chunkers without application startup."""

import importlib
import logging
import sys
import types
import unittest
from unittest.mock import patch

from test import PROJECT_ROOT


def _load_chunkers():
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
    utils.logger = logging.getLogger("outline-tests")
    packages["backend.infrastructure.observability"] = utils
    # Skip application initializers while loading the real algorithms and models.
    with patch.dict(sys.modules):
        for name in list(sys.modules):
            if name == "backend" or name.startswith("backend."):
                del sys.modules[name]
        sys.modules.update(packages)
        flow = importlib.import_module("backend.services.knowledge_service.flow.types")
        common = importlib.import_module("backend.services.knowledge_service.flow.chunker.title_chunker.common")
        group = importlib.import_module("backend.services.knowledge_service.flow.chunker.title_chunker.group_chunker")
        hierarchy = importlib.import_module("backend.services.knowledge_service.flow.chunker.title_chunker.hierarchy_chunker")
        return flow, common, group.GroupTitleChunker, hierarchy.HierarchyTitleChunker


FLOW, COMMON, GROUP, HIERARCHY = _load_chunkers()


class OutlineRegressionTest(unittest.TestCase):
    def make_document(self, count=101, title="Scope", depth=0):
        return FLOW.ParsedDocument(
            name="book.pdf",
            suffix=".pdf",
            blocks=[FLOW.DocumentBlock(title)] + [FLOW.DocumentBlock(f"ordinary body {i}") for i in range(count - 1)],
            outlines=[(title, depth, 0)],
        )

    def test_sparse_outline(self):
        document = self.make_document()
        result = GROUP().resolve_title_levels(document, document.blocks)
        self.assertEqual(result.source, "outline")
        self.assertEqual(result.levels, [1] + [COMMON.BODY_LEVEL] * 100)

    def test_outline_density_boundaries(self):
        for count in (1, 2, 33, 34, 100, 1000):
            with self.subTest(count=count):
                document = self.make_document(count, depth=2)
                result = GROUP().resolve_title_levels(document, document.blocks)
                self.assertEqual(result.source, "outline")
                self.assertEqual(result.levels[0], 3)

    def test_missing_or_unmatched_outline_falls_back(self):
        for outlines in ([], [("Nonexistent bookmark", 0, 0)]):
            with self.subTest(outlines=outlines):
                document = FLOW.ParsedDocument(
                    name="x.pdf",
                    suffix=".pdf",
                    blocks=[FLOW.DocumentBlock("# Native heading"), FLOW.DocumentBlock("body")],
                    outlines=outlines,
                )
                result = GROUP().resolve_title_levels(document, document.blocks)
                self.assertEqual(result.source, "frequency")
                self.assertEqual(result.levels[0], 1)

    def test_each_outline_entry_is_consumed_once(self):
        document = self.make_document()
        document.blocks[1] = FLOW.DocumentBlock("Scope")
        result = GROUP().resolve_title_levels(document, document.blocks)
        self.assertEqual(result.levels[:2], [1, COMMON.BODY_LEVEL])

    def test_outline_matching_normalizes_whitespace_and_preserves_depth(self):
        document = self.make_document(depth=2)
        document.blocks[0] = FLOW.DocumentBlock("  Ａ\u3000 B \t")
        document.outlines = [("Ａ B", 2, 0)]
        result = GROUP().resolve_title_levels(document, document.blocks)
        self.assertEqual(result.source, "outline")
        self.assertEqual(result.levels[0], 3)

    def test_table_and_image_blocks_do_not_consume_headings(self):
        document = self.make_document()
        document.blocks[:1] = [
            FLOW.DocumentBlock("Scope", kind="table"),
            FLOW.DocumentBlock("Scope", kind="image"),
            FLOW.DocumentBlock("Scope"),
        ]
        result = GROUP().resolve_title_levels(document, document.blocks)
        self.assertEqual(result.levels[:3], [COMMON.BODY_LEVEL, COMMON.BODY_LEVEL, 1])

    def test_both_strategies_preserve_heading_path_and_body(self):
        for strategy in (GROUP, HIERARCHY):
            with self.subTest(strategy=strategy.__name__):
                chunks = strategy(target_level=1, chunk_token_size=128).invoke(self.make_document())
                self.assertTrue(chunks)
                for chunk in chunks:
                    self.assertEqual(chunk.metadata.get("heading_path"), ["Scope"])
                text = "\n".join(chunk.text for chunk in chunks)
                self.assertIn("ordinary body 0", text)
                self.assertIn("ordinary body 99", text)

    def test_dense_outline_and_empty_document(self):
        document = self.make_document(2, depth=1)
        self.assertEqual(GROUP().resolve_title_levels(document, document.blocks).levels[0], 2)
        empty = FLOW.ParsedDocument(name="empty.pdf", suffix=".pdf")
        for strategy in (GROUP, HIERARCHY):
            with self.subTest(strategy=strategy.__name__):
                self.assertEqual(strategy().invoke(empty), [])


if __name__ == "__main__":
    unittest.main()
