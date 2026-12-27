from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services.knowledge_service.file_parser import (
    DocParser,
    DocxParser,
    ExcelParser,
    HtmlParser,
    ImageParser,
    MarkdownParser,
    PlainPdfParser,
    PptxParser,
    TextParser,
)
from backend.services.knowledge_service.file_parser.pdf_parser import OcrPdfParser, PdfParseError
from backend.services.knowledge_service.flow.extractor import BaseExtractor, Extractor, ExtractorResult
from backend.services.knowledge_service.flow.parser import Parser


def _small_text_pdf() -> bytes:
    stream = b"BT /F1 12 Tf 72 720 Td (Hello PDF) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    return _build_pdf(objects)


def _build_pdf(objects: list[bytes]) -> bytes:
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(
        f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    )
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode()
    )
    return bytes(data)


class ParserTest(unittest.IsolatedAsyncioTestCase):
    async def test_parser_routes_by_filename(self) -> None:
        parser = Parser()
        for name, content, expected in (
            ("sample.PDF", _small_text_pdf(), "PlainPdfParser"),
            ("sample.csv", b"name,value\nA,1", "ExcelParser"),
            ("sample.markdown", b"# Heading", "MarkdownParser"),
        ):
            with self.subTest(name=name):
                document = await parser.parse(content, file_name=name)
                self.assertEqual(expected, document.metadata["parser_class"])
        for name in ("", "sample", "sample.unknown"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                await parser.parse(b"# Heading", file_name=name)

    async def test_text_csv_markdown_and_html(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            text_path = root / "sample.txt"
            text_path.write_text("第一段\n\n第二段", encoding="utf-8")
            csv_path = root / "sample.csv"
            csv_path.write_text("name,value\nA,1\n", encoding="utf-8")
            md_path = root / "sample.md"
            md_path.write_text("# 标题\n\n正文", encoding="utf-8")
            html_path = root / "sample.html"
            html_path.write_text(
                "<html><body><h1>标题</h1><p>正文</p><script>x</script></body></html>",
                encoding="utf-8",
            )

            self.assertIn("第一段", await TextParser().parse(text_path))
            csv_parser = ExcelParser()
            self.assertIn("| name | value |", await csv_parser.parse(csv_path, file_name=csv_path.name))
            self.assertEqual("# 标题\n\n正文", await MarkdownParser().parse(md_path))
            self.assertNotIn("script", await HtmlParser().parse(html_path))

            json.dumps(await csv_parser.parse(csv_path, file_name=csv_path.name, as_json=True))
            for parser, path in (
                (TextParser(), text_path),
                (MarkdownParser(), md_path),
                (HtmlParser(), html_path),
            ):
                json.dumps(await parser.parse(path, as_json=True), ensure_ascii=False)

    async def test_office_parsers(self) -> None:
        from docx import Document
        from openpyxl import Workbook
        from pptx import Presentation

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            docx_path = root / "sample.docx"
            document = Document()
            document.add_heading("标题", level=1)
            document.add_paragraph("正文")
            document.save(docx_path)

            xlsx_path = root / "sample.xlsx"
            workbook = Workbook()
            worksheet = workbook.active
            worksheet.title = "数据"
            worksheet.append(["name", "value"])
            worksheet.append(["A", 1])
            workbook.save(xlsx_path)
            workbook.close()

            pptx_path = root / "sample.pptx"
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[1])
            slide.shapes.title.text = "标题"
            slide.placeholders[1].text = "正文"
            presentation.save(pptx_path)

            self.assertIn("# 标题", await DocxParser().parse(docx_path))
            self.assertIn("## 数据", await ExcelParser().parse(xlsx_path, file_name=xlsx_path.name))
            self.assertIn("幻灯片 1", await PptxParser().parse(pptx_path, file_name=pptx_path.name))

            json.dumps(
                await DocxParser().parse(docx_path, as_json=True),
                ensure_ascii=False,
            )
            json.dumps(
                await ExcelParser().parse(xlsx_path, file_name=xlsx_path.name, as_json=True),
                ensure_ascii=False,
            )
            json.dumps(
                await PptxParser().parse(pptx_path, file_name=pptx_path.name, as_json=True),
                ensure_ascii=False,
            )

    async def test_pdf_uses_configured_ocr_method(self) -> None:
        content = _small_text_pdf()
        with mock.patch.object(OcrPdfParser, "to_markdown", new_callable=mock.AsyncMock) as ocr:
            ocr.return_value = "OCR text"
            plain = await Parser().parse(content, file_name="sample.pdf")
            self.assertIn("Hello PDF", plain.markdown)
            ocr.assert_not_awaited()

            parser = Parser(parser_method="ocr")
            document = await parser.parse(content, file_name="sample.pdf")
            self.assertEqual("OCR text", document.markdown)
            self.assertTrue(document.metadata["ocr"])
            ocr.assert_awaited_once()

            ocr.side_effect = PdfParseError("ocr unavailable")
            with self.assertRaisesRegex(PdfParseError, "ocr unavailable"):
                await parser.parse(content, file_name="sample.pdf")

    async def test_plain_parser_reads_pdf_text_and_outlines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.pdf"
            path.write_bytes(_small_text_pdf())
            parser = PlainPdfParser()
            result, outlines = await parser(path)
        self.assertIn("Hello PDF", result)
        self.assertEqual([], outlines)

    async def test_image_and_doc_external_services_are_stubbed(self) -> None:
        first = mock.create_autospec(BaseExtractor, instance=True)
        first.service_name.return_value = "first"
        first.is_supported.return_value = True
        first.extractor_file.return_value = ExtractorResult("first", "image.png", success=False, error="failed")
        second = mock.create_autospec(BaseExtractor, instance=True)
        second.service_name.return_value = "second"
        second.is_supported.return_value = True
        second.extractor_file.return_value = ExtractorResult("second", "image.png", content="识别文本")
        first.aliases = second.aliases = ()
        image = await ImageParser(factory=Extractor([first, second])).parse(
            b"image", file_name="image.png", as_json=True
        )
        self.assertEqual(["识别文本"], image["lines"])
        first.extractor_file.assert_awaited_once()
        second.extractor_file.assert_awaited_once()

        with tempfile.TemporaryDirectory() as directory:
            doc_path = Path(directory) / "sample.doc"
            doc_path.write_bytes(b"fake doc")
            with mock.patch(
                "backend.services.knowledge_service.file_parser.doc_parser._request_tika",
                new=mock.AsyncMock(
                    return_value=(
                        "<html><body><p>正文</p></body></html>",
                        "text/html",
                    )
                ),
            ):
                result = await DocParser().parse(doc_path, as_json=True)
        self.assertIn("正文", result["text"])


if __name__ == "__main__":
    unittest.main()
