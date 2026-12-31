"""Integration checks with public upstream fixtures and generated documents."""

import unittest
from io import BytesIO
from pathlib import Path

from docx import Document
from office_formats.normalize import ConversionError, normalize
from openpyxl import Workbook
from pptx import Presentation
from test_ofd import archive, sample

from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.document_converter import DocumentConverter

from docling_serve import idle_unload

FIXTURES = Path("/fixtures")


def stream(name, data):
    return DocumentStream(name=name, stream=BytesIO(data))


class ConversionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.converter = DocumentConverter()

    def convert(self, name, data):
        result = self.converter.convert(stream(name, data))
        self.assertEqual(result.status.value, "success")
        self.assertEqual(result.input.file.name, name)
        return result.document.export_to_markdown()

    def test_public_office_documents(self):
        for suffix, expected, extensions in [
            ("doc", "Summer activities", ("doc", "dot", "wps")),
            ("xls", "freshwater ducks", ("xls", "xlt", "et")),
            ("ppt", "Test Table Slide", ("ppt", "pot", "pps", "dps")),
            ("rtf", "RTF support fixture", ("rtf",)),
            ("xlsb", "bbbbb", ("xlsb",)),
        ]:
            data = (FIXTURES / f"sample.{suffix}").read_bytes()
            for extension in extensions:
                with self.subTest(extension=extension):
                    self.assertIn(expected, self.convert(f"测试.{extension}", data))

    def test_modern_office_and_wps(self):
        marker = "中文办公测试"
        doc = Document()
        doc.add_paragraph(marker)
        sheet = Workbook()
        sheet.active.append(["Title", "Value"])
        sheet.active.append([marker, 387])
        slides = Presentation()
        slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = marker
        for obj, extensions in [
            (doc, ("docx", "WPS", "wpt")),
            (sheet, ("xlsx", "et", "ett")),
            (slides, ("pptx", "dps", "dpt")),
        ]:
            b = BytesIO()
            obj.save(b)
            for ext in extensions:
                with self.subTest(extension=ext):
                    self.assertIn(marker, self.convert(f"test.{ext}", b.getvalue()))

    def test_markdown_breaks_between_worksheets(self):
        book = Workbook()
        for i in range(6):
            sheet = book.active if i == 0 else book.create_sheet()
            sheet.append(["Title", "Value"])
            sheet.append([f"Marker{i}", i])
            if i == 2:
                sheet.sheet_state = "hidden"
        buf = BytesIO()
        book.save(buf)
        for ext in ("xlsx", "et"):
            result = self.converter.convert(stream(f"book.{ext}", buf.getvalue()))
            doc = result.document
            for compact in (True, False):
                plain = doc.export_to_markdown(compact_tables=compact)
                md = doc.export_to_markdown(
                    page_break_placeholder="<!-- split -->", compact_tables=compact
                )
                pages = md.split("<!-- split -->")
                self.assertEqual(len(pages), 5)
                self.assertNotIn("Marker2", md)
                for i, part in zip((0, 1, 3, 4, 5), pages, strict=True):
                    self.assertIn(f"Marker{i}", part)
                    self.assertEqual(part.count("Marker"), 1)
                self.assertEqual(md.replace("\n\n<!-- split -->", ""), plain)

    def test_ofd_and_batch_isolation(self):
        data = archive(sample())
        self.assertIn("第一页正文", self.convert("file.ofd", data))
        batch = [stream("bad.et", b"no workbook"), stream("book.ofd", data)]
        results = list(self.converter.convert_all(batch, raises_on_error=False))
        self.assertEqual([r.status.value for r in results], ["failure", "success"])
        self.assertNotIn("no workbook", str(results[0].errors))

    def test_limits_and_disallowed_output(self):
        with self.assertRaises(ConversionError):
            normalize(stream("large.svg", b"abc"), {InputFormat.IMAGE}, 2)
        with self.assertRaises(ConversionError):
            normalize(
                stream("test.ofd", archive(sample())), {InputFormat.PDF}, 1_000_000
            )

    def test_cpu_cleanup(self):
        import torch

        self.assertFalse(torch.accelerator.is_available())
        self.assertTrue(idle_unload.release_memory())
