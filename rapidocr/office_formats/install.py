"""Apply one version-checked integration point during the container build."""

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
