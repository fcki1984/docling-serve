"""Convert selected file inputs before Docling inspects ZIP members."""

import subprocess
from collections.abc import Container
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from docling.backend.docx.drawingml.utils import convert_to_modern_format
from docling.datamodel.base_models import DocumentStream, InputFormat

from .images import convert_image
from .ofd import extract_ofd

_WPS = {
    ".wps": ("doc", InputFormat.DOCX, "word/document.xml"),
    ".wpt": ("doc", InputFormat.DOCX, "word/document.xml"),
    ".et": ("xls", InputFormat.XLSX, "xl/workbook.xml"),
    ".ett": ("xls", InputFormat.XLSX, "xl/workbook.xml"),
    ".dps": ("ppt", InputFormat.PPTX, "ppt/presentation.xml"),
    ".dpt": ("ppt", InputFormat.PPTX, "ppt/presentation.xml"),
}
_IMAGE = {".avif", ".heic", ".heif", ".svg"}
_TARGETS = {
    **dict.fromkeys(_IMAGE, InputFormat.IMAGE),
    **{suffix: entry[1] for suffix, entry in _WPS.items()},
    ".xlsb": InputFormat.XLSX,
    ".ofd": InputFormat.MD,
}
_OLE = bytes.fromhex("d0cf11e0a1b11ae1")


class ConversionError(ValueError):
    """A public, content-free message for one failed document."""


def _office(raw: bytes, suffix: str) -> bytes:
    stream = BytesIO(raw)
    # OLE files can also contain a valid embedded ZIP directory.
    if raw.startswith(b"PK\x03\x04"):
        with ZipFile(stream) as archive:
            parts = {s.lower() for s in archive.namelist()}
            if len(parts) > 32768 or "[content_types].xml" not in parts:
                raise ValueError("Invalid Office package")
            if suffix in _WPS and _WPS[suffix][2] in parts:
                # A WPS extension can wrap standard OOXML. Avoid a lossy round trip.
                return raw
            if suffix not in (".et", ".ett", ".xlsb") or "xl/workbook.bin" not in parts:
                raise ValueError("Unrecognized workbook or WPS package")
        source = "xlsb"
    elif suffix in _WPS and raw.startswith(_OLE):
        # The extension distinguishes the three OLE families more reliably
        # than a guess from the position of the first sector in the file.
        source = _WPS[suffix][0]
    else:
        raise ValueError("Unrecognized WPS or XLSB data")
    # Use Docling's isolated profile, macro/link restrictions and process timeout.
    return convert_to_modern_format(stream, source, _TARGETS[suffix].value).getvalue()


def normalize(
    obj: Path | DocumentStream,
    allowed: Container[InputFormat],
    max_file_size: int,
) -> tuple[DocumentStream, InputFormat] | None:
    suffix = Path(obj.name).suffix.lower()
    target = _TARGETS.get(suffix)
    if target is None:
        return None
    if target not in allowed:
        raise ConversionError(f"Conversion to {target.value} is disabled.")
    limit = min(max_file_size, (64 if suffix in _IMAGE else 256) * 1024 * 1024)
    if suffix == ".svg":
        limit = min(limit, 4 * 1024 * 1024)
    try:
        if isinstance(obj, Path):
            with obj.open("rb") as file:
                raw = file.read(limit + 1)
        else:
            obj.stream.seek(0)
            raw = obj.stream.read(limit + 1)
        if len(raw) > limit:
            raise ConversionError(f"{suffix} input exceeds the limit of {limit} bytes.")
        if suffix in _IMAGE:
            data = convert_image(raw, suffix)
        elif suffix == ".ofd":
            data = extract_ofd(raw)
        else:
            data = _office(raw, suffix)
    except ConversionError:
        raise
    except (
        ValueError,
        BadZipFile,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        if suffix == ".ofd":
            message = "Cannot extract OFD text. Check the package and its text layer."
        elif suffix in _WPS:
            message = "Unsupported WPS data. Save it as DOCX, XLSX or PPTX and retry."
        else:
            message = f"Cannot convert {suffix}. Check the format, size and encryption."
        raise ConversionError(message) from exc
    return DocumentStream(name=obj.name, stream=BytesIO(data)), target
