"""Decode a static image on white for Docling OCR, in a bounded subprocess."""

import io
import re
import subprocess
import sys

_MAX_INPUT = 64 * 1024 * 1024
_MAX_SVG = 4 * 1024 * 1024
_FORMATS = {".heic": "HEIF", ".heif": "HEIF", ".avif": "AVIF", ".svg": "SVG"}
_SVG_NS = "http://www.w3.org/2000/svg"
_SVG_TAGS = frozenset(
    "svg g defs title desc style path rect circle ellipse line polyline polygon "
    "text tspan linearGradient radialGradient stop clipPath".split()
)
_RESOURCES = {"linearGradient", "radialGradient", "clipPath"}
_LOCAL_URL = re.compile(r"""url\(\s*['"]?#([\w.:-]+)['"]?\s*\)""", re.I)
_UNSAFE_CSS = re.compile(r"url\s*\(|@|\\|/\*|javascript\s*:|expression\s*\(", re.I)


def convert_image(raw: bytes, suffix: str) -> bytes:
    """Return one opaque PNG. The HEIF primary image or first AVIF frame is used."""
    limit = _MAX_SVG if suffix == ".svg" else _MAX_INPUT
    if suffix not in _FORMATS or not 0 < len(raw) <= limit:
        raise ValueError("Unsupported image format or input size")
    try:
        # Keep native decoders out of the service process. No shell, paths or
        # input-derived command options are passed to the renderer.
        result = subprocess.run(
            [sys.executable, __file__, suffix],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=25,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Image conversion timed out") from exc
    if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid, unsafe or oversized image")
    return result.stdout


def _safe_svg(raw: bytes) -> str:
    from lxml import etree

    parser = etree.XMLParser(
        resolve_entities=False, load_dtd=False, no_network=True, remove_comments=True
    )
    root = etree.fromstring(raw, parser)
    tree = root.getroottree()
    if (
        root.tag not in ("svg", f"{{{_SVG_NS}}}svg")
        or tree.docinfo.doctype
        or tree.xpath("//processing-instruction()")
    ):
        raise ValueError("Expected static SVG without DTD or processing instructions")

    _check_canvas(root)
    _check_nodes(root)
    if etree.QName(root).namespace is None:
        root.set("xmlns", _SVG_NS)
    return etree.tostring(root, encoding="unicode")


def _check_canvas(root) -> None:
    # Reject large pixel canvases before rasterization. For physical or
    # relative units the renderer resolves the dimensions under RLIMIT_AS.
    dimensions = []
    for key in ("width", "height"):
        length = root.get(key, "").strip().removesuffix("px")
        if re.fullmatch(r"[0-9.]+(?:[eE][+-]?[0-9]+)?", length):
            size = float(length)
            if not 0 < size <= 8192:
                raise ValueError("Invalid SVG length")
            dimensions.append(size)
    if len(dimensions) == 2 and dimensions[0] * dimensions[1] > 16_000_000:
        raise ValueError("SVG canvas too large")


def _check_nodes(root) -> None:
    from lxml import etree

    # No image, use, nested resources or script. Only local gradients and
    # clipping paths may be referenced, and these must have no references.
    ids = {}
    refs = set()
    for count, node in enumerate(root.iter(), 1):
        name = etree.QName(node)
        if (
            count > 50_000
            or name.namespace not in (None, _SVG_NS)
            or name.localname not in _SVG_TAGS
        ):
            raise ValueError("Unsupported SVG element or too many elements")
        if "id" in node.attrib:
            key = node.get("id")
            if key in ids:
                raise ValueError("Duplicate SVG ID")
            ids[key] = name.localname
        for attr in node.attrib:
            key = etree.QName(attr).localname.lower()
            if key.startswith("on") or key in ("href", "src", "base"):
                raise ValueError("SVG link or event")
        values = list(node.attrib.values())
        if name.localname == "style":
            values.append("".join(node.itertext()))
        for value in values:
            if _UNSAFE_CSS.search(_LOCAL_URL.sub("", value)):
                raise ValueError("Unsafe SVG style")
            targets = _LOCAL_URL.findall(value)
            if targets:
                if (
                    name.localname == "style"
                    or name.localname in _RESOURCES
                    or any(
                        etree.QName(parent).localname in _RESOURCES
                        for parent in node.iterancestors()
                    )
                ):
                    raise ValueError("Nested SVG resource")
                refs.update(targets)
    if any(ids.get(key) not in _RESOURCES for key in refs):
        raise ValueError("Invalid SVG resource target")


def _decode(raw: bytes, fmt: str) -> bytes:
    from PIL import Image, ImageOps

    if fmt == "SVG":
        import resvg_py

        png = resvg_py.svg_to_bytes(
            svg_string=_safe_svg(raw),
            background="#ffffff",
            dpi=96,
            font_family="DejaVu Sans",
            max_depth=64,
        )
        with Image.open(io.BytesIO(png), formats=["PNG"]) as rendered:
            if (
                max(rendered.size) > 8192
                or rendered.width * rendered.height > 16_000_000
            ):
                raise ValueError("SVG canvas too large")
        return png

    if fmt == "HEIF":
        from pillow_heif import register_heif_opener

        register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)
    else:
        from PIL import AvifImagePlugin

        AvifImagePlugin.DEFAULT_MAX_THREADS = 4
    with Image.open(io.BytesIO(raw), formats=[fmt]) as im:
        if max(im.size) > 32768 or im.width * im.height > 50_000_000:
            raise ValueError("Image too large")
        ImageOps.exif_transpose(im, in_place=True)
        if max(im.size) > 32768 or im.width * im.height > 50_000_000:
            raise ValueError("Decoded image too large")
        rgb = Image.new("RGB", im.size, "white")
        if im.has_transparency_data:
            rgba = im.convert("RGBA")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
        else:
            rgb.paste(im)
        out = io.BytesIO()
        rgb.save(out, format="PNG")
        return out.getvalue()


if __name__ == "__main__":
    import os
    import resource

    fmt = _FORMATS[sys.argv[1]]

    # Python 3.14 reserves a large virtual address range at startup. Limit
    # additional address space, including allocations by the native codecs.
    with open("/proc/self/statm") as statm:
        baseline = int(statm.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    memory = baseline + (512 if fmt == "SVG" else 1536) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.stdout.buffer.write(_decode(sys.stdin.buffer.read(), fmt))
