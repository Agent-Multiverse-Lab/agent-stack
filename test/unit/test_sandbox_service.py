"""沙箱工作区文件读取在预览与可编辑模式下的截断契约单元测试。"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.services.workspace_service import files as sandbox_service
from backend.services.workspace_service.filesystem import MAX_FILE_PREVIEW_CHARS, MAX_FILE_PREVIEW_LINES


class SandboxServiceReadFileTest(unittest.IsolatedAsyncioTestCase):
    async def _read_with_content(self, content: str, *, editable: bool = False):
        files = SimpleNamespace(read_text=MagicMock(return_value=content))
        with patch.object(sandbox_service, "_owned_workspace", new=AsyncMock(return_value=files)):
            return await sandbox_service.read_workspace_file(
                MagicMock(),
                uid="alice",
                thread_id="thread-1",
                path="/workspace/report.txt",
                editable=editable,
            )

    async def test_preview_truncates_when_line_count_exceeds_limit(self) -> None:
        content = "line\n" * (MAX_FILE_PREVIEW_LINES + 500)
        result = await self._read_with_content(content, editable=False)
        self.assertTrue(result.truncated)
        self.assertEqual(result.content, "line\n" * MAX_FILE_PREVIEW_LINES)

    async def test_editable_does_not_truncate_over_line_limit_within_char_limit(self) -> None:
        content = "line\n" * (MAX_FILE_PREVIEW_LINES + 500)
        self.assertLessEqual(len(content), MAX_FILE_PREVIEW_CHARS)
        result = await self._read_with_content(content, editable=True)
        self.assertFalse(result.truncated)
        self.assertEqual(result.content, content)

    async def test_editable_at_exact_char_limit_with_many_lines_is_not_truncated(self) -> None:
        content = "a\n" * (MAX_FILE_PREVIEW_CHARS // 2)
        self.assertEqual(len(content), MAX_FILE_PREVIEW_CHARS)
        self.assertGreater(content.count("\n"), MAX_FILE_PREVIEW_LINES)
        result = await self._read_with_content(content, editable=True)
        self.assertFalse(result.truncated)
        self.assertEqual(result.content, content)

    async def test_editable_truncates_when_char_count_exceeds_limit(self) -> None:
        for label, content in (
            ("single-line", "a" * (MAX_FILE_PREVIEW_CHARS + 1)),
            ("multi-line", "a\n" * (MAX_FILE_PREVIEW_CHARS // 2) + "x"),
        ):
            with self.subTest(case=label):
                result = await self._read_with_content(content, editable=True)
                self.assertTrue(result.truncated)
                self.assertEqual(len(result.content), MAX_FILE_PREVIEW_CHARS)
                self.assertEqual(result.content, content[:MAX_FILE_PREVIEW_CHARS])

    async def test_preview_truncates_single_line_exceeding_char_limit(self) -> None:
        content = "a" * (MAX_FILE_PREVIEW_CHARS + 1)
        result = await self._read_with_content(content, editable=False)
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.content), MAX_FILE_PREVIEW_CHARS)


if __name__ == "__main__":
    unittest.main()
