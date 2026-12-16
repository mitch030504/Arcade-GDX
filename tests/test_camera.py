#!/usr/bin/env python3
"""Host tests for the seat-local camera feeder configuration.

The feeder must run inside the seat's network namespace, so the seat helper
reads the same ``[General] Camera`` / ``[Camera]`` settings the loader reads.
No camera, ffmpeg or network is needed here.
"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import camera  # noqa: E402


class SeatConfigTests(unittest.TestCase):
    def _ini(self, text):
        root = tempfile.mkdtemp(prefix="agdx-camera-ini-")
        self.addCleanup(shutil.rmtree, root, True)
        path = os.path.join(root, "mkdxhook.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_enabled_section_returns_device_and_port(self):
        path = self._ini("[General]\nCamera = 1\n"
                         "[Camera]\nDevice = /dev/video7\nPort = 9302\n")
        self.assertEqual(camera.seat_config(path), ("/dev/video7", 9302))

    def test_defaults_when_camera_section_is_absent(self):
        path = self._ini("[General]\nCamera = 1\n")
        self.assertEqual(camera.seat_config(path), ("/dev/video0", 9202))

    def test_disabled_camera_is_not_served(self):
        path = self._ini("[General]\nCamera = 0\n[Camera]\nPort = 9302\n")
        self.assertIsNone(camera.seat_config(path))

    def test_absent_general_section_is_not_served(self):
        path = self._ini("[Options]\nOnlineMatching = 1\n"
                         "[Camera]\nPort = 9302\n")
        self.assertIsNone(camera.seat_config(path))

    def test_malformed_port_falls_back_to_default(self):
        path = self._ini("[General]\nCamera = 1\n"
                         "[Camera]\nPort = not-a-port\n")
        self.assertEqual(camera.seat_config(path), ("/dev/video0", 9202))

    def test_out_of_range_port_is_not_served(self):
        path = self._ini("[General]\nCamera = 1\n[Camera]\nPort = 0\n")
        self.assertIsNone(camera.seat_config(path))

    def test_missing_file_is_not_served(self):
        self.assertIsNone(camera.seat_config("/nonexistent/mkdxhook.ini"))


if __name__ == "__main__":
    unittest.main()
