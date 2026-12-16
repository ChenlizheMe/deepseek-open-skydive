"""Exercise private capture buffers and multi-monitor layout without reading a desktop."""

import ctypes
import unittest
from unittest.mock import Mock

from PySide6.QtGui import QColor, QImage

from skydive.windows_capture import _Header, _Magnifier


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.camera = object.__new__(_Magnifier)
        self.camera.user = Mock()
        self.camera.mag = Mock()
        self.camera.child = 1
        self.camera.size = (3, 2)
        self.camera.frame = None

    def test_callback_copies_a_complete_frame_and_never_reuses_stale_data(self):
        header = _Header(width=3, height=2, stride=12, offset=4, size=28)
        pixels = ctypes.create_string_buffer(b"skip" + bytes.fromhex("dd9a2aff") * 6)
        self.assertTrue(self.camera._receive(1, ctypes.addressof(pixels), header))
        pixels[4] = 0
        self.assertEqual(self.camera.frame.pixelColor(0, 0).name(), "#2a9add")
        self.assertIsNone(self.camera._grab(0, 0))
        header.size -= 1
        self.assertFalse(self.camera._receive(1, ctypes.addressof(pixels), header))
        self.assertIsNone(self.camera.frame)

    def test_negative_origin_larger_than_primary_and_odd_dimensions(self):
        self.camera.user.GetSystemMetrics.side_effect = (4, 2)

        def tile(x, y):
            image = QImage(*self.camera.size, QImage.Format.Format_RGB32)
            image.fill(QColor(x + 5, y + 1, 100))
            return image

        self.camera._grab = Mock(side_effect=tile)
        image = self.camera.read((-5, -1, 5, 3), (17, 18))
        self.assertEqual(image.size().toTuple(), (5, 3))
        self.assertEqual(self.camera._grab.call_count, 4)
        self.assertEqual(image.pixelColor(0, 0), QColor(0, 0, 100))
        self.assertEqual(image.pixelColor(4, 2), QColor(2, 1, 100))
        self.assertEqual(list(self.camera.mag.MagSetWindowFilterList.call_args.args[3]), [17, 18])

    def test_unavailable_filter_or_missing_tile_falls_back_without_partial_image(self):
        self.camera.user.GetSystemMetrics.side_effect = (4, 2, 4, 2)
        self.camera.mag.MagSetWindowFilterList.side_effect = (False, True)
        tile = QImage(3, 2, QImage.Format.Format_RGB32)
        tile.fill(QColor("green"))
        self.camera._grab = Mock(side_effect=[tile, None])
        self.assertIsNone(self.camera.read((0, 0, 3, 2), (17,)))
        self.camera._grab.assert_not_called()
        self.assertIsNone(self.camera.read((-5, -1, 5, 3), (17,)))
        self.assertEqual(self.camera._grab.call_count, 2)
