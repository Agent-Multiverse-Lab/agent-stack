"""解析器只导出正文引用的本地资源，保留相对路径和 Markdown 标题。"""

from io import BytesIO
from zipfile import ZipFile

import pytest

from backend.services.knowledge_service.parsing.artifacts import extract_markdown_archive, local_image_links, replace_image_links


def test_only_local_markdown_images_are_discovered_in_order():
    markdown = """
![一](fig/a.png)
![重复](fig/a.png)
![外链](https://example.org/fig.png)
![远程](//cdn.example.org/img.png)
[普通链接](notes.md)
`![代码](fake.png)`
![二][cover]

[cover]: fig/b.png "图二"
"""
    assert local_image_links(markdown) == ["fig/a.png", "fig/b.png"]


def test_replacement_respects_whole_paths_escaping_and_link_titles():
    markdown = '![图一](<fig/a b.png> "原图")\n![图二](fig/a%20b.png)\n![缩略图](fig/a%20b.png.thumb)'
    result = replace_image_links(markdown, {"fig/a%20b.png": "images/new file.png"})
    assert result == '![图一](<images/new%20file.png> "原图")\n![图二](images/new%20file.png)\n![缩略图](fig/a%20b.png.thumb)'


def test_full_markdown_keeps_same_named_images_in_distinct_subdirectories(tmp_path):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("a.md", "目录")
        archive.writestr("pages/full.md", '![一](a/map.png) ![二][ref] ![重复](a/map.png)\n\n[ref]: b/map.png "图二"')
        archive.writestr("pages/a/map.png", b"first")
        archive.writestr("pages/b/map.png", b"second")
        archive.writestr("pages/unused.png", b"not referenced")

    markdown = extract_markdown_archive(data, tmp_path)

    assert markdown == '![一](images/pages/a/map.png) ![二][ref] ![重复](images/pages/a/map.png)\n\n[ref]: images/pages/b/map.png "图二"'
    assert {p.relative_to(tmp_path).as_posix(): p.read_bytes() for p in tmp_path.rglob("*.png")} == {"images/pages/a/map.png": b"first", "images/pages/b/map.png": b"second"}


@pytest.mark.parametrize(("target", "reason"), [("%2E%2E/private.png", "不安全的资源路径"), ("absent.png", "缺少 Markdown 资源")])
def test_invalid_local_reference_cannot_produce_a_resource(tmp_path, target, reason):
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("full.md", f"![图]({target})")
    with pytest.raises(ValueError, match=reason):
        extract_markdown_archive(data, tmp_path)
    assert list(tmp_path.iterdir()) == []
