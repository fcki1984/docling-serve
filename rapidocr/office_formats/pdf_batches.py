"""Process a standard PDF in bounded page ranges with one set of models."""

from __future__ import annotations

import logging
import time
from copy import copy
from io import BytesIO
from pathlib import Path

from docling.backend.abstract_backend import AbstractDocumentBackend
from docling.datamodel.base_models import (
    ConversionStatus,
    DoclingComponentType,
    ErrorItem,
    FailureCategory,
    InputFormat,
    Page,
)
from docling.datamodel.document import ConversionResult, InputDocument
from docling.datamodel.progress import ProgressReporter
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling_core.types.doc import DoclingDocument

from docling_serve.idle_unload import release_memory

_log = logging.getLogger(__name__)
_BATCH_SIZE = 30
_ATTEMPTS = 2


class _BatchFailure(Exception):
    def __init__(self, category: FailureCategory, message: str):
        super().__init__(message)
        self.category = category


def _check_deadline(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _BatchFailure(FailureCategory.TIMEOUT, "Document timeout exceeded.")
    return remaining


def _merge(
    result: ConversionResult, index: DoclingDocument._DocIndex, part: ConversionResult
) -> None:
    # Docling Core's incremental concatenate rewrites all document references.
    # Initializing the offset at start - 1 keeps non-1 ranges in source coordinates.
    index.index(part.document)
    if not result.pages:
        result.document = DoclingDocument(
            name=part.document.name, origin=part.document.origin
        )
    # The HTTP export needs the document, not the OCR cells, page render cache,
    # parsed pages, or intermediate layout predictions.
    result.pages.extend(Page(page_no=p.page_no, size=p.size) for p in part.pages)
    result.confidence.pages.update(part.confidence.pages)
    for name, timing in part.timings.items():
        previous = result.timings.get(name)
        if previous is None:
            result.timings[name] = timing
        else:
            previous.count += timing.count
            previous.times.extend(timing.times)
            previous.start_timestamps.extend(timing.start_timestamps)


class BatchedPdfPipeline(StandardPdfPipeline):
    """Use Docling's native page_range, keeping one HTTP job and one result."""

    def execute(
        self,
        in_doc: InputDocument,
        raises_on_error: bool,
        progress: ProgressReporter | None = None,
    ) -> ConversionResult:
        first, end = in_doc.limits.page_range
        first = max(1, first)
        end = min(end, in_doc.page_count)
        if in_doc.format != InputFormat.PDF or end - first + 1 <= _BATCH_SIZE:
            return super().execute(in_doc, raises_on_error, progress)

        start, stop = first, end
        try:
            timeout = self.pipeline_options.document_timeout
            deadline = time.monotonic() + timeout if timeout is not None else None
            backend = in_doc._backend
            assert backend is not None
            backend_cls = type(backend)
            original = backend.path_or_stream
            # Keep immutable input bytes. The parser owns and closes each stream.
            try:
                source = (
                    original.getvalue() if isinstance(original, BytesIO) else original
                )
            finally:
                in_doc.release()
            del backend, original
            if source is None:
                raise _BatchFailure(
                    FailureCategory.SOURCE_UNAVAILABLE, "PDF unavailable."
                )
            result = ConversionResult(input=in_doc)
            index = DoclingDocument._DocIndex()
            index._max_page = first - 1
            for start in range(first, end + 1, _BATCH_SIZE):
                stop = min(start + _BATCH_SIZE - 1, end)
                for attempt in range(1, _ATTEMPTS + 1):
                    if attempt > 1:
                        release_memory()
                    _check_deadline(deadline)
                    _log.info(
                        "PDF batch pages %d-%d of %d, attempt %d",
                        start,
                        stop,
                        end,
                        attempt,
                    )
                    try:
                        part = self._convert_range(
                            in_doc, source, backend_cls, start, stop, deadline
                        )
                    except _BatchFailure as exc:
                        if attempt == _ATTEMPTS or exc.category in (
                            FailureCategory.TIMEOUT,
                            FailureCategory.POLICY,
                            FailureCategory.SOURCE_UNAVAILABLE,
                        ):
                            raise
                        _log.warning("Retrying PDF batch pages %d-%d", start, stop)
                        continue
                    _check_deadline(deadline)
                    _merge(result, index, part)
                    del part
                    release_memory()
                    if progress is not None:
                        for number in range(start, stop + 1):
                            progress.page_completed(number, end - first + 1, True)
                    break
            result.document._update_from_index(index)
            _check_deadline(deadline)
            result.status = ConversionStatus.SUCCESS
            return result
        except Exception as exc:
            # Never expose an incomplete text as a successful RAG input. In
            # particular, WebUI accepts PARTIAL_SUCCESS and would index it.
            category = FailureCategory.UNKNOWN
            message = "PDF processing failed."
            if isinstance(exc, _BatchFailure):
                category = exc.category
                message = str(exc)
            message = f"PDF pages {start}-{stop}: {message}"
            if raises_on_error:
                raise RuntimeError(message) from exc
            return ConversionResult(
                input=in_doc,
                status=ConversionStatus.FAILURE,
                errors=[
                    ErrorItem(
                        component_type=DoclingComponentType.PIPELINE,
                        module_name=type(self).__name__,
                        category=category,
                        page_no=start,
                        error_message=message,
                    )
                ],
            )

    def _convert_range(
        self,
        original: InputDocument,
        source: bytes | Path,
        backend_cls: type[AbstractDocumentBackend],
        start: int,
        stop: int,
        deadline: float | None,
    ) -> ConversionResult:
        batch = InputDocument(
            path_or_stream=BytesIO(source) if isinstance(source, bytes) else source,
            format=InputFormat.PDF,
            backend=backend_cls,
            backend_options=original.backend_options,
            filename=original.file.name,
            limits=original.limits.model_copy(update={"page_range": (start, stop)}),
        )
        if not batch.valid or batch.document_hash != original.document_hash:
            batch.release()
            raise _BatchFailure(
                FailureCategory.SOURCE_UNAVAILABLE,
                "PDF input changed or is unavailable.",
            )
        # The converter caches pipelines across requests. Never mutate its
        # options or give each range a fresh document timeout.
        try:
            remaining = _check_deadline(deadline)
        except _BatchFailure:
            batch.release()
            raise
        runner = self
        if remaining is not None:
            runner = copy(self)
            runner.pipeline_options = self.pipeline_options.model_copy(
                update={"document_timeout": remaining}
            )
        part = StandardPdfPipeline.execute(runner, batch, raises_on_error=False)
        if part.has_errors(FailureCategory.POLICY):
            raise _BatchFailure(FailureCategory.POLICY, "Conversion disallowed.")
        if part.has_errors(FailureCategory.TIMEOUT):
            raise _BatchFailure(FailureCategory.TIMEOUT, "Document timeout exceeded.")
        expected = list(range(start, stop + 1))
        if (
            part.status != ConversionStatus.SUCCESS
            or part.errors
            or sorted(part.document.pages) != expected
            or [p.page_no for p in part.pages] != expected
        ):
            category = (
                part.errors[0].category
                if part.errors
                else FailureCategory.BACKEND_FAILURE
            )
            raise _BatchFailure(
                category, "Batch conversion failed or returned incomplete pages."
            )
        return part
