"""Exercise real PDF ranges, document joins and failure recovery without a model."""

import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2 as pdfium
from office_formats.pdf_batches import BatchedPdfPipeline

from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
from docling.datamodel.base_models import (
    ConversionStatus,
    FailureCategory,
    InputFormat,
    Page,
)
from docling.datamodel.document import ConversionResult, InputDocument
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.datamodel.progress import ProgressReporter
from docling.datamodel.settings import DocumentLimits
from docling.pipeline.base_pipeline import get_expected_page_nos
from docling_core.types.doc import (
    BoundingBox,
    DocItemLabel,
    DoclingDocument,
    ProvenanceItem,
    Size,
)


class RangePipeline(BatchedPdfPipeline):
    """Use actual parsers and Docling serialization with deterministic page labels."""

    def __init__(self, fail_at=None, failures=0, timeout=None):
        self.pipeline_options = PdfPipelineOptions(document_timeout=timeout)
        self.calls = []
        self.fail_at = fail_at
        self.failures = failures

    def _build_document(self, conv_res: ConversionResult) -> ConversionResult:
        pages = get_expected_page_nos(conv_res)
        self.calls.append((pages[0], pages[-1]))
        conv_res.status = ConversionStatus.SUCCESS
        if (
            pages[0] == self.fail_at
            and self.calls.count(self.calls[-1]) <= self.failures
        ):
            # One missing page must invalidate the range even if marked success.
            pages.pop()
        conv_res.document = DoclingDocument(name="test")
        for number in pages:
            size = Size(width=300, height=400)
            conv_res.pages.append(Page(page_no=number, size=size))
            conv_res.document.add_page(page_no=number, size=size)
            if number == 33:  # no text on this page
                continue
            text = f"Label{number:03}"
            conv_res.document.add_text(
                text=text,
                label=DocItemLabel.TEXT,
                prov=ProvenanceItem(
                    page_no=number,
                    charspan=(0, len(text)),
                    bbox=BoundingBox(l=10, t=30, r=120, b=10),
                ),
            )
        return conv_res

    def _assemble_document(self, conv_res):
        return conv_res

    def _enrich_document(self, conv_res):
        return conv_res


class PdfBatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        buf = BytesIO()
        pdf = pdfium.PdfDocument.new()
        for _ in range(68):
            pdf.new_page(width=300, height=400).close()
        pdf.save(buf)
        pdf.close()
        cls.pdf = buf.getvalue()

    def source(self, first=1, last=90, path=None):
        doc = InputDocument(
            path_or_stream=path or BytesIO(self.pdf),
            format=InputFormat.PDF,
            filename="test.pdf",
            backend=PyPdfiumDocumentBackend,
            limits=DocumentLimits(page_range=(first, last)),
        )
        self.assertTrue(doc.valid)
        return doc

    def test_retry_just_the_incomplete_batch_and_keep_page_numbers(self):
        pipeline = RangePipeline(fail_at=32, failures=1, timeout=600)
        events = []
        source = self.source(first=2)
        result = pipeline.execute(
            source, False, ProgressReporter(callbacks=[events.append])
        )
        self.assertEqual(pipeline.calls, [(2, 31), (32, 61), (32, 61), (62, 68)])
        self.assertEqual(result.status, ConversionStatus.SUCCESS, result.errors)
        self.assertEqual(source.limits.page_range, (2, 90))
        self.assertIsNone(source._backend)
        self.assertEqual(pipeline.pipeline_options.document_timeout, 600)
        self.assertEqual([e.page_no for e in events], list(range(2, 69)))
        self.assertEqual(events[-1].total_pages, 67)
        doc = DoclingDocument.model_validate_json(result.document.model_dump_json())
        self.assertEqual(sorted(doc.pages), list(range(2, 69)))
        expected = [n for n in range(2, 69) if n != 33]
        self.assertEqual([t.prov[0].page_no for t in doc.texts], expected)
        md = doc.export_to_markdown(page_break_placeholder="SPLIT")
        self.assertEqual(
            [p.strip() for p in md.split("SPLIT")], [f"Label{n:03}" for n in expected]
        )

    def test_failure_never_exports_earlier_batches(self):
        pipeline = RangePipeline(fail_at=31, failures=2)
        result = pipeline.execute(self.source(), False)
        self.assertEqual(pipeline.calls, [(1, 30), (31, 60), (31, 60)])
        self.assertEqual(result.status, ConversionStatus.FAILURE)
        self.assertIn("31-60", result.errors[0].error_message)
        self.assertFalse(result.document.pages)
        self.assertFalse(result.pages)

    def test_file_input_and_short_range(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.pdf"
            path.write_bytes(self.pdf)
            pipeline = RangePipeline()
            result = pipeline.execute(self.source(first=4, last=34, path=path), True)
            self.assertEqual(result.status, ConversionStatus.SUCCESS)
            self.assertEqual(pipeline.calls, [(4, 33), (34, 34)])
            self.assertEqual(sorted(result.document.pages), list(range(4, 35)))
            result = pipeline.execute(self.source(first=4, last=33), True)
            self.assertEqual(pipeline.calls[-1], (4, 33))
            self.assertEqual(len(result.pages), 30)

    def test_deadline_is_not_reset_for_each_batch(self):
        result = RangePipeline(timeout=0.000001).execute(self.source(), False)
        self.assertEqual(result.status, ConversionStatus.FAILURE)
        self.assertEqual(result.errors[0].category, FailureCategory.TIMEOUT)
        self.assertFalse(result.document.pages)
