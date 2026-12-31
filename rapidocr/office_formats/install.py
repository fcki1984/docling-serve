"""Apply version-checked input and worksheet fixes during the container build."""

from importlib.metadata import version
from pathlib import Path
from sysconfig import get_path

# Use the common per-document path after source resolution. This covers sync,
# async and mixed batches without exposing server paths or changing the API.
anchor = "            format = self._guess_format(obj, format_options)\n"
hook = """            from office_formats.normalize import ConversionError, normalize

            try:
                converted = normalize(obj, format_options, self.limits.max_file_size)
            except ConversionError as exc:
                yield self._build_invalid_input_document(
                    name=obj.name,
                    format_options=format_options,
                    rejection=InputRejection(
                        message=str(exc), category=FailureCategory.BACKEND_FAILURE
                    ),
                )
                continue
            if converted is None:
                format = self._guess_format(obj, format_options)
            else:
                obj, format = converted
                backend_input = obj
"""
path = Path(get_path("purelib")) / "docling/datamodel/document.py"
text = path.read_text(encoding="utf-8")
if (
    version("docling-slim") != "2.159.0"
    or text.count(anchor) != 1
    or "office_formats" in text
):
    raise RuntimeError(
        "Review the Docling format integration before updating the base."
    )
updated = text.replace(anchor, hook)
compile(updated, str(path), "exec")
path.write_text(updated, encoding="utf-8")

# A sheet group emits all its tables at once. The general page walker then
# sees the first cell's page number too late, after it emitted the next sheet.
# Serialize each visible group with the same options and separate the groups.
path = Path(get_path("purelib")) / "docling_core/types/doc/document.py"
text = path.read_text(encoding="utf-8")
anchor = r"""        ser_res = serializer.serialize()

        if delim != "\n\n":"""
hook = r"""        if page_break_placeholder and page_no is None and doc.groups and doc.groups[0].label == GroupLabel.SHEET:
            sheets = [ref.resolve(doc) for ref in doc.body.children]
            if sheets and all(isinstance(s, GroupItem) and s.label == GroupLabel.SHEET for s in sheets):
                return ("\n\n" + page_break_placeholder + "\n\n").join(
                    serializer.serialize(item=sheet).text
                    for sheet in sheets
                    if sheet.content_layer in my_layers
                )
"""
if version("docling-core") != "2.110.0" or text.count(anchor) != 1 or hook in text:
    raise RuntimeError("Review Excel Markdown pagination before updating Docling Core.")
updated = text.replace(anchor, hook + anchor)
compile(updated, str(path), "exec")
path.write_text(updated, encoding="utf-8")

# Keep the normal manager's input checks, policy, converter cache and export.
# The same pipeline class serves images, which take the unmodified fast path.
path = Path(get_path("purelib")) / "docling_jobkit/convert/manager.py"
text = path.read_text(encoding="utf-8")
anchor = """            pdf_format_option = PdfFormatOption(
                pipeline_options=pipeline_options,
                backend=backend,
            )"""
hook = """            from office_formats.pdf_batches import BatchedPdfPipeline
            pdf_format_option = PdfFormatOption(
                pipeline_cls=BatchedPdfPipeline,
                pipeline_options=pipeline_options,
                backend=backend,
            )"""
if version("docling-jobkit") != "3.11.0" or text.count(anchor) != 1 or hook in text:
    raise RuntimeError("Review PDF batching before updating Docling Jobkit.")
updated = text.replace(anchor, hook)
compile(updated, str(path), "exec")
path.write_text(updated, encoding="utf-8")
