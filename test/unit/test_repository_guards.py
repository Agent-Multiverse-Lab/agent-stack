"""Mutation fixtures prove repository checks reject violations, not just today's files."""

import runpy
import tempfile
import unittest
from pathlib import Path

from test import PROJECT_ROOT

checks = runpy.run_path(str(PROJECT_ROOT / ".github/workflows/scripts/check_repository.py"))
check = checks["check"]
check_imports = checks["check_imports"]
check_links = checks["check_links"]


class RepositoryGuardsTest(unittest.TestCase):
    def test_live_repository(self):
        self.assertEqual([], check(PROJECT_ROOT))

    def test_parser_storage_imports_are_rejected_with_aliases(self):
        for source in ("import backend.infrastructure.database as db", "from backend.infrastructure import storage", "from ....infrastructure.database import models", "import PyPDF2", "from redis.asyncio import Redis"):
            with self.subTest(source=source):
                self.assertTrue(check_imports("backend/services/knowledge_service/file_parser/new_parser.py", source))

    def test_model_http_dependency_is_rejected(self):
        self.assertTrue(check_imports("backend/services/model_service/mapper.py", "from backend.api.router.models.schemas import ModelProviderResponse"))

    def test_business_modules_do_not_depend_on_http(self):
        for package in ("agent", "extension", "knowledge", "model", "identity", "workspace"):
            path = f"backend/services/{package}_service/example.py"
            with self.subTest(package=package):
                self.assertTrue(check_imports(path, "from ...api.router import models"))
                self.assertTrue(check_imports(path, "from fastapi import HTTPException"))
                self.assertEqual([], check_imports(path, f"import backend.services.{package}_service.schemas"))

    def test_cross_service_repository_access_is_rejected(self):
        path = "backend/services/workspace_service/files.py"
        self.assertTrue(check_imports(path, "from backend.services.agent_service.repositories import AgentSessionRepository"))
        self.assertTrue(check_imports(path, "from ..identity_service import repository"))
        self.assertEqual([], check_imports(path, "from backend.services.agent_service import resolve_workdir"))
        self.assertEqual([], check_imports("backend/services/agent_service/projects.py", "from .repositories import ProjectRepository"))

    def test_literal_dynamic_imports_are_checked(self):
        for source in (
            'import importlib\nimportlib.import_module("backend.api.router.models.schemas")',
            'from importlib import import_module as load\nload("backend.api")',
            '__import__("backend.api.router")',
            'import importlib as lib\nlib.import_module("...infrastructure.database", package="backend.services.knowledge_service")',
        ):
            with self.subTest(source=source):
                path = "backend/services/knowledge_service/file_parser/new.py" if "database" in source else "backend/services/model_service/mapper.py"
                self.assertTrue(check_imports(path, source))

    def test_parser_can_reuse_ocr_and_pypdf(self):
        self.assertEqual([], check_imports("backend/services/knowledge_service/file_parser/pdf_parser.py", "from backend.services.knowledge_service.flow.extractor import Extractor\nfrom pypdf import PdfReader"))

    def test_subagent_adapter_may_call_run_services(self):
        self.assertEqual([], check_imports("backend/services/agent_service/collaboration/dispatch.py", "from backend.services.agent_service.execution.runs import create_run"))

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
