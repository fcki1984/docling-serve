import unittest
from io import BytesIO

from office_formats.images import convert_image
from PIL import Image
from pillow_heif import register_heif_opener


class ImageConversionTests(unittest.TestCase):
    def test_real_codecs_orientation_and_alpha(self):
        register_heif_opener()
        source = Image.new("RGBA", (64, 32), (0, 0, 0, 128))
        source.paste((0, 0, 0, 0), (32, 0, 64, 32))
        exif = Image.Exif()
        exif[274] = 6
        for fmt, suffix in (("HEIF", ".heic"), ("HEIF", ".heif"), ("AVIF", ".avif")):
            with self.subTest(suffix=suffix):
                data = BytesIO()
                source.save(data, format=fmt, exif=exif.tobytes())
                png = convert_image(data.getvalue(), suffix)
                with Image.open(BytesIO(png)) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.size, (32, 64))
                    self.assertEqual(image.mode, "RGB")
                    self.assertTrue(
                        all(115 < c < 140 for c in image.getpixel((16, 16)))
                    )
                    self.assertTrue(all(c > 245 for c in image.getpixel((16, 48))))
                    self.assertFalse(image.getexif())

    def test_svg_viewbox_gradient_and_transparency(self):
        data = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 32">
        <defs><linearGradient id="g">
            <stop offset="0" stop-color="red"/><stop offset="1" stop-color="blue"/>
        </linearGradient></defs>
        <rect width="32" height="32" fill="url(#g)"/></svg>"""
        with Image.open(BytesIO(convert_image(data, ".svg"))) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (64, 32))
            self.assertGreater(image.getpixel((1, 16))[0], 220)
            self.assertGreater(image.getpixel((30, 16))[2], 220)
            self.assertEqual(image.getpixel((48, 16))[:3], (255, 255, 255))

    def test_svg_text_on_white(self):
        svg = b'<svg width="200" height="64"><text x="10" y="40">TEST</text></svg>'
        with Image.open(BytesIO(convert_image(svg, ".svg"))) as image:
            self.assertLess(image.convert("L").getextrema()[0], 80)
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255, 255))

    def test_svg_rejects_external_resources_active_content_and_recursion(self):
        for fragment in (
            '<image href="file:///tmp/absent"/>',
            '<image href="data:image/svg+xml;base64,QQ=="/>',
            '<a xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="https://invalid"/>',
            '<rect style="fill:Url(https://invalid)"/>',
            r"<style>rect{fill:u\72l(https://invalid)}</style>",
            '<style>@import "file:///tmp/nothing";</style>',
            "<script>alert(1)</script>",
            '<rect onload="alert(1)"/>',
            "<foreignObject/>",
            '<use id="x" href="#x"/>',
            '<clipPath id="a"><rect clip-path="url(#a)"/></clipPath>',
            "<g>" * 300 + "</g>" * 300,
        ):
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                convert_image(
                    f'<svg width="64" height="64">{fragment}</svg>'.encode(), ".svg"
                )

    def test_invalid_images_and_limits(self):
        for suffix in (".heif", ".heic", ".avif", ".svg", ".png"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                convert_image(b"invalid image", suffix)
        for data in (
            b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///tmp/absent">]><svg>&x;</svg>',
            b'<?xml-stylesheet href="https://invalid"?><svg/>',
            b'<svg width="8200" height="1"/>',
            b'<svg width="5000px" height="5000px"/>',
            b'<svg width="0" height="0"/>',
            b" " * (4 * 1024 * 1024 + 1),
        ):
            with self.assertRaises(ValueError):
                convert_image(data, ".svg")
