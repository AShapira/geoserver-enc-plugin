"""Exercise the manager's map checks using PNG fixtures independent of the decoder."""
from pathlib import Path
import struct
import sys
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from catalogue_smoke import BlankChartError, check_png, png_rgba


def png(kind, row, width, *, palette=b'', transparency=b'', depth=8):
    def chunk(name, data):
        return (struct.pack('>I', len(data)) + name + data
                + struct.pack('>I', zlib.crc32(name + data)))

    data = b'\x89PNG\r\n\x1a\n'
    data += chunk(b'IHDR', struct.pack('>IIBBBBB', width, 1, depth, kind, 0, 0, 0))
    if palette:
        data += chunk(b'PLTE', palette)
    if transparency:
        data += chunk(b'tRNS', transparency)
    return data + chunk(b'IDAT', zlib.compress(b'\0' + row)) + chunk(b'IEND', b'')


class ChartPNGTest(unittest.TestCase):
    def test_blank_threshold(self):
        for count in (1, 10, 11):
            for kind, channels in ((0, 1), (2, 3), (4, 2), (6, 4)):
                with self.subTest(count=count, kind=kind):
                    data = png(kind, b''.join(bytes([i]) * channels for i in range(count)), count)
                    if count > 10:
                        check_png(data, (count, 1))
                    else:
                        with self.assertRaises(BlankChartError):
                            check_png(data, (count, 1))

    def test_alpha_only_variation(self):
        pixels = b''.join(bytes([10, 70, 0, i]) for i in range(16))
        data = png(6, pixels, 16)
        with self.assertRaises(BlankChartError):
            check_png(data, (16, 1))
        self.assertEqual(png_rgba(data, (16, 1)).tobytes(), pixels)

    def test_palette_uses_rgb_and_preserves_transparency(self):
        palette = b'\x01\x02\x03' * 12
        indices = bytes(range(12))
        data = png(3, indices, 12, palette=palette, transparency=indices)
        with self.assertRaises(BlankChartError):
            check_png(data, (12, 1))
        expected = b''.join(b'\x01\x02\x03' + bytes([i]) for i in indices)
        self.assertEqual(png_rgba(data, (12, 1)).tobytes(), expected)
        varied = png(3, indices, 12, palette=bytes(range(36)))
        check_png(varied, (12, 1))

    def test_packed_grayscale_and_rgb_transparency(self):
        grayscale = png(0, b'\x1b', 4, depth=2)
        self.assertEqual(png_rgba(grayscale, (4, 1))[0, :, 0].tolist(), [0, 85, 170, 255])
        rgb = png(2, bytes([1, 2, 3, 2, 2, 3]), 2, transparency=struct.pack('>HHH', 1, 2, 3))
        self.assertEqual(png_rgba(rgb, (2, 1))[0, :, 3].tolist(), [0, 255])

    def test_16_bit_samples(self):
        gray = png(0, struct.pack('>2H', 200, 512), 2, depth=16)
        self.assertEqual(png_rgba(gray, (2, 1))[0, :, 0].tolist(), [200, 255])
        rgba = png(6, struct.pack('>4H', 0x1122, 0x3344, 0x5566, 0x7788), 1, depth=16)
        self.assertEqual(png_rgba(rgba, (1, 1))[0, 0].tolist(), [0x11, 0x33, 0x55, 0x77])

    def test_invalid_data_and_dimensions(self):
        data = png(0, b'x', 1)
        with self.assertRaisesRegex(ValueError, 'Expected .* chart'):
            check_png(data, (512, 512))
        for invalid in (b'<ServiceException/>', data[:17], data.replace(b'IDAT', b'JUNK')):
            with self.subTest(data=invalid), self.assertRaises((RuntimeError, ValueError)):
                check_png(invalid, (1, 1))
