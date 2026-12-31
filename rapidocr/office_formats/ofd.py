"""Read the text layer of an OFD package without rendering or verifying it."""

import math
import string
import zlib
from io import BytesIO
from xml.etree.ElementTree import Element, ParseError
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

_MAX_XML = 8 * 1024 * 1024
_MAX_TOTAL_XML = 64 * 1024 * 1024
_MAX_PARTS = 4096
# Marko decodes character references after recognizing Markdown, HTML and URLs.
_LITERAL = str.maketrans({ch: f"&#{ord(ch)};" for ch in string.punctuation})


def _resolve(parent: str, location: str | None) -> str:
    path = (location or "").strip().replace("\\", "/")
    if not path or ":" in path or path.startswith("//") or "\0" in path:
        raise ValueError("Invalid or external OFD reference")
    parts = [] if path.startswith("/") else parent.split("/")[:-1]
    for part in path.split("/"):
        if part == "..":
            if not parts:
                raise ValueError("OFD reference escapes package root")
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _coordinate(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid OFD text coordinate")
    return number


def _page_text(page: Element) -> str:
    # OFD coordinates are in millimetres. TextCode positions are local to
    # their TextObject and omitted coordinates continue the preceding run.
    runs = []
    for obj in page.findall("{*}Content//{*}TextObject"):
        if obj.get("Visible") in ("false", "0"):
            continue
        bounds = obj.get("Boundary", "").split()
        left, top = map(_coordinate, bounds[:2]) if bounds else (0, 0)
        x = y = 0.0
        for code in obj.findall("{*}TextCode"):
            if "X" in code.attrib:
                x = _coordinate(code.attrib["X"])
            if "Y" in code.attrib:
                y = _coordinate(code.attrib["Y"])
            if code.text:
                runs.append((top + y, left + x, code.text))

    runs.sort(key=lambda run: run[0])
    lines = []
    start = 0
    while start < len(runs):
        end = start + 1
        while end < len(runs) and runs[end][0] - runs[start][0] <= 0.5:
            end += 1
        row = sorted(runs[start:end], key=lambda run: run[1])
        lines.append("".join(run[2] for run in row).strip())
        start = end
    return "  \n".join(lines).strip()


def _literal_markdown(text: str) -> str:
    # Docling restores literal text when exporting Markdown. Keep link and
    # image destinations inert in that second Markdown document as well.
    text = text.replace("](", r"]\(").replace("]:", r"]\:")
    return text.translate(_LITERAL)


def _validate_entries(package: ZipFile) -> None:
    entries = package.infolist()
    if len(entries) > 32768 or len({e.filename for e in entries}) != len(entries):
        raise ValueError("Too many or duplicate entries in OFD package")


def _read_package(package: ZipFile) -> bytes:
    _validate_entries(package)
    seen = set()
    remaining = _MAX_TOTAL_XML

    def read_xml(path: str, root: str) -> Element:
        nonlocal remaining
        if path in seen or len(seen) >= _MAX_PARTS:
            raise ValueError("Repeated or excessive OFD XML references")
        seen.add(path)
        try:
            entry = package.getinfo(path)
        except KeyError as exc:
            raise ValueError(f"Missing OFD {root} XML") from exc
        if entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or entry.flag_bits & 1:
            raise ValueError("Unsupported OFD compression or encryption")
        if entry.file_size > min(_MAX_XML, remaining):
            raise ValueError("OFD XML size limit exceeded")
        remaining -= entry.file_size
        element = fromstring(package.read(entry), forbid_dtd=True)
        if element.tag.split("}")[-1] != root:
            raise ValueError(f"Expected OFD {root} XML")
        return element

    manifest = read_xml("OFD.xml", "OFD")
    bodies = manifest.findall("{*}DocBody")
    if not bodies:
        raise ValueError("Missing OFD DocBody")
    output = BytesIO()
    for body in bodies:
        path = _resolve("OFD.xml", body.findtext("{*}DocRoot"))
        document = read_xml(path, "Document")
        refs = document.findall("{*}Pages/{*}Page")
        if not refs:
            raise ValueError("Missing OFD pages")
        for ref in refs:
            page = read_xml(_resolve(path, ref.get("BaseLoc")), "Page")
            if text := _page_text(page):
                if output.tell():
                    output.write(b"\n\n")
                output.write(_literal_markdown(text).encode("utf-8"))
                if output.tell() > _MAX_TOTAL_XML:
                    raise ValueError("OFD text size limit exceeded")
    if not output.tell():
        raise ValueError("OFD has no extractable text layer (scans require OCR)")
    return output.getvalue()


def extract_ofd(raw: bytes) -> bytes:
    """Return UTF-8 literal Markdown in document and page reference order."""
    try:
        with ZipFile(BytesIO(raw)) as package:
            return _read_package(package)
    except (BadZipFile, EOFError, zlib.error, NotImplementedError) as exc:
        raise ValueError("Damaged or unsupported OFD archive") from exc
    except (DefusedXmlException, ParseError, LookupError) as exc:
        raise ValueError("Unsafe or malformed OFD XML") from exc
