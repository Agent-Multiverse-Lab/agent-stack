"""完整文件树比较包括空文件和行尾变化，预览受资源限制。"""

import base64
import unittest

from backend.services.extension_service.skills.package import SkillPackage
from backend.services.extension_service.skills.versions import MAX_DIFF_BYTES, MAX_DIFF_LINES, MAX_TEXT_BYTES, compare_packages


def package(**files: bytes) -> SkillPackage:
    manifest = "---\nname: sample\ndescription: Test\n---\nBody\n"
    return SkillPackage.parse(manifest, {k: base64.b64encode(v).decode() for k, v in files.items()})


class SkillComparisonTest(unittest.TestCase):
    def test_empty_files_newlines_and_binary(self):
        before = package(old=b"", binary=b"\0", text="正文".encode(), same=b"abc")
        after = package(new=b"", binary=b"abc", text="正文\n".encode(), same=b"abc")
        files = {change.path: change for change in compare_packages(before, after).files}
        self.assertEqual(set(files), {"old", "new", "binary", "text"})
        self.assertEqual(files["old"].status, "removed")
        self.assertEqual(files["new"].status, "added")
        self.assertTrue(files["binary"].binary)
        self.assertIsNone(files["binary"].diff)
        self.assertIn("-正文\n\\ No newline at end of file\n+正文\n", files["text"].diff)

    def test_limits_keep_all_paths_and_allow_smaller_changes(self):
        before = package(cost=b"x\n" * 2100)
        after = package(
            cost=b"y\n" * 2100, large=b"x" * (MAX_TEXT_BYTES + 1),
            lines=b"\n" * (MAX_DIFF_LINES + 1), small=b"visible",
        )
        changes = compare_packages(before, after).files
        self.assertEqual([c.path for c in changes], ["cost", "large", "lines", "small"])
        self.assertTrue(all(c.truncated and c.diff is None for c in changes[:3]))
        self.assertIn("+visible", changes[-1].diff)

    def test_limits_apply_to_the_entire_comparison(self):
        for content in (b"a" * MAX_TEXT_BYTES, b"a\n" * 1500):
            target = package(**{str(i): content for i in range(6)})
            changes = compare_packages(package(), target).files
            self.assertEqual(len(changes), 6)
            self.assertFalse(changes[0].truncated)
            self.assertTrue(changes[-1].truncated)
            preview = "".join(c.diff or "" for c in changes)
            self.assertLessEqual(len(preview.encode()), MAX_DIFF_BYTES)
            self.assertLessEqual(preview.count("\n"), MAX_DIFF_LINES)
