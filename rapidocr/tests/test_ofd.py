import unittest
from io import BytesIO
from unittest.mock import patch
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from office_formats.ofd import extract_ofd


def archive(files):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as package:
        for path, contents in files.items():
            package.writestr(path, contents)
    return stream.getvalue()


def document(*locations):
    pages = "".join(f'<Page BaseLoc="{loc}"/>' for loc in locations)
    return f'<Document xmlns="http://www.ofdspec.org/2016"><Pages>{pages}</Pages></Document>'


def page(text):
    return (
        '<Page><Content><Layer><TextObject Boundary="10 20 80 10">'
        f'<TextCode X="0" Y="4">{escape(text)}</TextCode>'
        "</TextObject></Layer></Content></Page>"
    )


def sample():
    return {
        "OFD.xml": """
            <ofd:OFD xmlns:ofd="http://www.ofdspec.org/2016">
              <ofd:DocBody><ofd:DocRoot>/Doc_0/Document.xml</ofd:DocRoot>
                <ofd:Signatures>ignored.xml</ofd:Signatures></ofd:DocBody>
              <ofd:DocBody><ofd:DocRoot>Doc_1/Document.xml</ofd:DocRoot></ofd:DocBody>
            </ofd:OFD>""",
        "Doc_0/Document.xml": document(
            "./Pages/2/Content.xml", "/Doc_0/Pages/1/Content.xml"
        ),
        "Doc_0/Pages/1/Content.xml": page("第二页"),
        "Doc_0/Pages/2/Content.xml": """
            <Page xmlns="http://www.ofdspec.org/2016"><Content><Layer>
              <TextObject Boundary="10 20 80 15"><TextCode Y="4">第二行</TextCode>
                <TextCode Y="10">第三行</TextCode></TextObject>
              <TextObject Boundary="40 10 20 8"><TextCode Y="3">正文</TextCode></TextObject>
              <TextObject Boundary="10 10 20 8"><TextCode X="1" Y="3.1">第一</TextCode>
                <TextCode>页</TextCode></TextObject>
              <TextObject Visible="false"><TextCode>隐藏</TextCode></TextObject>
            </Layer></Content></Page>""",
        "Doc_1/Document.xml": document("../Pages/3/Content.xml"),
        "Pages/3/Content.xml": page("另一份文档"),
    }


class OfdTests(unittest.TestCase):
    def test_multiple_documents_in_reference_order(self):
        self.assertEqual(
            extract_ofd(archive(sample())).decode(),
            "第一页正文  \n第二行  \n第三行\n\n第二页\n\n另一份文档",
        )

    def test_docling_reads_literal_text(self):
        from docling.datamodel.base_models import DocumentStream, InputFormat
        from docling.document_converter import DocumentConverter

        files = sample()
        literal = (
            "![图](file:///a) [链接](javascript:alert(1)) <img src='https://invalid/'>"
        )
        files["Pages/3/Content.xml"] = page(literal)
        markdown = extract_ofd(archive(files))
        stream = DocumentStream(name="text.md", stream=BytesIO(markdown))
        doc = (
            DocumentConverter(allowed_formats=[InputFormat.MD]).convert(stream).document
        )
        text = doc.export_to_text()
        self.assertLess(text.index("第一页正文"), text.index("第二页"))
        self.assertIn("第一页正文\n第二行\n第三行", text)
        self.assertIn(literal.replace("](", r"]\("), text)
        self.assertNotIn("](", doc.export_to_markdown())
        self.assertFalse(doc.pictures)
        self.assertFalse(any(item.hyperlink for item in doc.texts))

    def test_no_text(self):
        files = sample()
        for key in files:
            if key.endswith("Content.xml"):
                files[key] = (
                    "<Page><Content><Layer><ImageObject/></Layer></Content></Page>"
                )
        with self.assertRaisesRegex(ValueError, "OCR"):
            extract_ofd(archive(files))

    def test_invalid_packages(self):
        for raw in (b"invalid", archive({}), archive({"OFD.xml": "<OFD>"})):
            with self.subTest(raw=raw[:12]), self.assertRaises(ValueError):
                extract_ofd(raw)

    def test_forbidden_references(self):
        for location in ("../../outside", "file:///etc/hosts", "//example.org/x", ""):
            files = sample()
            files["Doc_0/Document.xml"] = document(location)
            with (
                self.subTest(location=location),
                self.assertRaisesRegex(ValueError, "reference"),
            ):
                extract_ofd(archive(files))

    def test_unsafe_xml(self):
        files = sample()
        files["Pages/3/Content.xml"] = (
            '<!DOCTYPE Page [<!ENTITY x SYSTEM "file:///etc/hosts">]>'
            + page("xx").replace("xx", "&x;")
        )
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            extract_ofd(archive(files))

    def test_repeated_references(self):
        files = sample()
        files["Doc_0/Document.xml"] = document(
            "Pages/1/Content.xml", "./Pages/1/Content.xml"
        )
        with self.assertRaisesRegex(ValueError, "Repeated"):
            extract_ofd(archive(files))

    def test_size_limits(self):
        raw = archive(sample())
        for limit in ("_MAX_TOTAL_XML", "_MAX_XML"):
            with (
                patch(f"office_formats.ofd.{limit}", 512),
                self.assertRaisesRegex(ValueError, "size limit"),
            ):
                extract_ofd(raw)
