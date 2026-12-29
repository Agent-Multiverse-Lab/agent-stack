import unittest
import zipfile
from io import BytesIO

from backend.services.extension_service.skills.package import SkillPackage

DOC = "---\nname: data-check\ndescription: Inspect columns\nmetadata:\n  version: '1.0'\n---\nRead the table.\n"


def archive(files):
    result = BytesIO()
    with zipfile.ZipFile(result, "w") as z:
        for path, content in files.items():
            z.writestr(path, content)
    return result.getvalue()


class SkillPackageTest(unittest.TestCase):
    def test_hash_includes_nested_assets_and_ignores_zip_layout(self):
        first = SkillPackage.upload("a.zip", archive({"demo/SKILL.md": DOC, "demo/assets/a": b"\xff"}))
        second = SkillPackage.upload("b.zip", archive({"assets/a": b"\xff", "SKILL.md": DOC}))
        self.assertEqual(first.content_hash, second.content_hash)
        self.assertNotEqual(first.content_hash, SkillPackage.upload("a.md", DOC.encode()).content_hash)
        self.assertEqual(first, SkillPackage.upload("roundtrip.zip", first.archive()))

    def test_rejects_ambiguous_paths_links_and_invalid_manifests(self):
        with self.assertRaises(ValueError):
            SkillPackage.parse(DOC, {"nested/SKILL.md": "YWJj"})
        link = zipfile.ZipInfo("link")
        link.external_attr = 0o120777 << 16
        for path in ("../outside", "a/../b", "/x", r"a\b", "foo/SKILL.md", "SKILL.md/inner", link):
            with self.subTest(path=path), self.assertRaises(ValueError):
                SkillPackage.upload("bad.zip", archive({"SKILL.md": DOC, path: b"x"}))
        for data in ("No header", DOC.replace("data-check", "../test"), DOC.replace("Inspect columns", "")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                SkillPackage.upload("bad.md", data.encode())
