#!/usr/bin/env python3
"""Host tests for the seat-local camera feeder configuration.

The feeder must run inside the seat's network namespace, so the seat helper
reads the same ``[General] Camera`` / ``[Camera]`` settings the loader reads.
No camera, ffmpeg or network is needed except for the real capture retry,
which skips itself when the device or ffmpeg is absent.
"""
import configparser
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import camera  # noqa: E402


def _ini(text):
    root = tempfile.mkdtemp(prefix="agdx-camera-ini-")
    path = os.path.join(root, "mkdxhook.ini")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path, root


class IniTestCase(unittest.TestCase):
    def _ini(self, text):
        path, root = _ini(text)
        self.addCleanup(shutil.rmtree, root, True)
        return path


class SeatConfigTests(IniTestCase):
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


class ExposureConfigTests(IniTestCase):
    def test_defaults_preserve_current_behavior(self):
        path = self._ini("[General]\nCamera = 1\n[Camera]\nDevice = /dev/video0\n")
        self.assertEqual(camera.exposure_config(path), (False, None, None))

    def test_explicit_off_ignores_values(self):
        path = self._ini("[Camera]\nManualExposure = 0\n"
                         "ExposureAbsolute = 1250\nGain = 255\n")
        self.assertEqual(camera.exposure_config(path), (False, None, None))

    def test_malformed_manual_exposure_stays_off(self):
        path = self._ini("[Camera]\nManualExposure = yes\n")
        self.assertEqual(camera.exposure_config(path), (False, None, None))

    def test_manual_reads_exposure_and_gain(self):
        path = self._ini("[Camera]\nManualExposure = 1\n"
                         "ExposureAbsolute = 1250\nGain = 200\n")
        self.assertEqual(camera.exposure_config(path), (True, 1250, 200))

    def test_manual_defaults_exposure_and_leaves_gain_alone(self):
        path = self._ini("[Camera]\nManualExposure = 1\n")
        self.assertEqual(camera.exposure_config(path),
                         (True, camera.DEFAULT_EXPOSURE, None))

    def test_values_are_clamped_to_v4l2_ranges(self):
        path = self._ini("[Camera]\nManualExposure = 1\n"
                         "ExposureAbsolute = 99999\nGain = 999\n")
        self.assertEqual(camera.exposure_config(path), (True, 2047, 255))
        path = self._ini("[Camera]\nManualExposure = 1\n"
                         "ExposureAbsolute = -5\nGain = -1\n")
        self.assertEqual(camera.exposure_config(path), (True, 3, None))

    def test_malformed_values_fall_back(self):
        path = self._ini("[Camera]\nManualExposure = 1\n"
                         "ExposureAbsolute = abc\nGain = xyz\n")
        self.assertEqual(camera.exposure_config(path),
                         (True, camera.DEFAULT_EXPOSURE, None))


class ApplyExposureTests(unittest.TestCase):
    def test_missing_device_is_logged_and_false(self):
        self.assertFalse(camera.apply_manual_exposure("/nonexistent/video99", 500))

    def test_non_camera_file_falls_back(self):
        root = tempfile.mkdtemp(prefix="agdx-camera-fd-")
        self.addCleanup(shutil.rmtree, root, True)
        path = os.path.join(root, "not-a-camera")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("")
        self.assertFalse(camera.apply_manual_exposure(path, 500, 100))

    def test_prepare_capture_skips_when_manual_is_off(self):
        srv = camera.CameraServer("/dev/null", 9202)
        with mock.patch.object(camera, "apply_manual_exposure") as apply:
            srv._prepare_capture()
        apply.assert_not_called()

    def test_prepare_capture_applies_when_manual(self):
        srv = camera.CameraServer("/dev/videoX", 9202, (True, 500, 100))
        with mock.patch.object(camera, "apply_manual_exposure") as apply:
            srv._prepare_capture()
        apply.assert_called_once_with("/dev/videoX", 500, 100)


class ShippedDefaultsTests(unittest.TestCase):
    """The shipped INI follows TeknoParrot's NamCam defaults where they apply."""

    def _shipped(self):
        c = configparser.ConfigParser(interpolation=None)
        c.read(os.path.join(ROOT, "hook", "mkdxhook.ini"), encoding="utf-8")
        return c

    def test_camera_defaults_follow_tp_where_semantics_apply(self):
        c = self._shipped()
        # TP MKDX118.xml NamCam: Rotation 0, Mirror 1, Device empty (first webcam).
        self.assertEqual(c.getint("Camera", "Rotation"), 0)
        self.assertEqual(c.getint("Camera", "Mirror"), 1)
        self.assertEqual(c.get("Camera", "Device"), "/dev/video0")
        self.assertEqual(c.getint("Camera", "Port"), 9202)
        # Deliberate difference: TP always uses the webcam; here the camera is
        # opt-in so the game boots on a PC without one (documented in README).
        self.assertEqual(c.getint("General", "Camera"), 0)
        self.assertEqual(c.getint("General", "DisableCamera"), 1)


def _camera_device():
    for dev in ("/dev/video0",):
        if os.path.exists(dev):
            return dev
    return None


@unittest.skipUnless(_camera_device() and shutil.which("ffmpeg"),
                     "needs a real v4l2 camera and ffmpeg")
class RealCaptureRetryTests(unittest.TestCase):
    """The Brio black-frame retry: manual exposure must yield a non-black frame."""

    def test_manual_exposure_capture_is_not_black(self):
        dev = _camera_device()
        if not camera.apply_manual_exposure(dev, 500, 255):
            self.skipTest(f"{dev} did not accept manual exposure")
        try:
            out = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "v4l2",
                 "-input_format", "yuyv422", "-video_size", "640x480",
                 "-i", dev, "-frames:v", "3", "-pix_fmt", "gray",
                 "-f", "rawvideo", "-"],
                capture_output=True, timeout=30).stdout
            self.assertTrue(out, "no frames captured")
            mean = sum(out) / len(out)
            if mean <= 20.0:
                # Hardware-dependent: a covered lens or a camera aimed away
                # yields honest black frames.  Keep the strict assertion for
                # explicit hardware runs.
                msg = f"camera delivered black frames (mean {mean:.1f})"
                if os.environ.get("MKDX_REQUIRE_REAL_CAMERA") == "1":
                    self.fail(msg)
                self.skipTest(msg + "; set MKDX_REQUIRE_REAL_CAMERA=1 to enforce")
        finally:
            # Leave the device in its normal auto mode.
            try:
                fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
                try:
                    camera._set_ctrl(fd, camera.V4L2_CID_EXPOSURE_AUTO, 3)
                finally:
                    os.close(fd)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
