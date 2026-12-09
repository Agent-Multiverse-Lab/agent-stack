"""Mutation fixtures prove repository checks reject violations, not just today's files."""

import runpy
import tempfile
import unittest
from pathlib import Path

checks = runpy.run_path(str(Path(__file__).resolve().parents[1] / ".github/workflows/scripts/check_repository.py"))
check = checks["check"]
check_imports = checks["check_imports"]
check_links = checks["check_links"]


class RepositoryGuardsTest(unittest.TestCase):
    def test_live_repository(self):
        self.assertEqual([], check(Path(__file__).resolve().parents[1]))

    def test_parser_storage_imports_are_rejected_with_aliases(self):
        for source in ("import backend.database as db", "from backend import storage", "from ...database import models", "import PyPDF2", "from redis.asyncio import Redis"):
            with self.subTest(source=source):
                self.assertTrue(check_imports("backend/knowledge/file_parser/new_parser.py", source))

    def test_model_http_dependency_is_rejected(self):
        self.assertTrue(check_imports("backend/model/mapper.py", "from backend.api.entities.model import ModelProviderResponse"))

    def test_literal_dynamic_imports_are_checked(self):
        for source in (
            'import importlib\nimportlib.import_module("backend.api.entities.model")',
            'from importlib import import_module as load\nload("backend.api")',
            '__import__("backend.api.entities")',
            'import importlib as lib\nlib.import_module("..database", package="backend.knowledge")',
        ):
            with self.subTest(source=source):
                path = "backend/knowledge/file_parser/new.py" if "database" in source else "backend/model/mapper.py"
                self.assertTrue(check_imports(path, source))

    def test_parser_can_reuse_ocr_and_pypdf(self):
        self.assertEqual([], check_imports("backend/knowledge/file_parser/pdf_parser.py", "from backend.knowledge.flow.extractor import Extractor\nfrom pypdf import PdfReader"))

    def test_subagent_adapter_may_call_run_services(self):
        self.assertEqual([], check_imports("backend/agents/middlewares/subagent_middlware.py", "from backend.service.agent_run_service import create_run"))

    def test_links_and_anchors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "target.md").write_text("# 中文标题\n# Same\n# Same\n", encoding="utf-8")
            (root / "source.md").write_text("# Here\n", encoding="utf-8")
            valid = "[one](target.md#中文标题)\n[two](target.md#same-1)\n[self](#here)\n[web](https://example.invalid/x)\n[ref]: target.md#same\n```md\n[x](missing-example)\n```"
            self.assertEqual([], check_links(root, "source.md", valid))
            self.assertEqual([], check_links(root, "source.md", '`[x](example.md)` and ``[y](example.md)``'))
            self.assertEqual([], check_links(root, "source.md", '[label][ref]\n[ref]: target.md\n<code><img src="example.svg"></code>'))
            for link in ("[x](missing.md)", "[x](target.md#missing)", "[x]: missing.md", "[missing][absent]", '<img src="missing.svg">'):
                with self.subTest(link=link):
                    self.assertEqual(1, len(check_links(root, "source.md", link)))


if __name__ == "__main__":
    unittest.main()
