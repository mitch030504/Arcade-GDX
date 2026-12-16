"""Host tests for CustomResolution parsing/validation and launcher gamescope sizing."""
import configparser
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agdx import play, resolution


class TestResolutionParse(unittest.TestCase):
    def test_defaults_and_aliases(self):
        for text in (None, "", "   ", "auto", "AUTO", "default", "Cabinet"):
            self.assertEqual(resolution.parse_resolution(text), "1360x768")
        self.assertEqual(resolution.resolution_size("auto"), (1360, 768))

    def test_valid_sizes_and_normalization(self):
        cases = {
            "1360x768": "1360x768",
            " 1920x1080 ": "1920x1080",
            "1920X1080": "1920x1080",
            "2560x1440": "2560x1440",
            "3840x2160": "3840x2160",
            "320x240": "320x240",
            "7680x4320": "7680x4320",
            "01920x01080": "1920x1080",
            "640x480": "640x480",
        }
        for text, expected in cases.items():
            self.assertEqual(resolution.parse_resolution(text), expected, text)
        self.assertEqual(resolution.resolution_size("1920X1080"), (1920, 1080))

    def test_invalid_sizes_return_none_and_size_falls_back(self):
        bad = (
            "1920", "1920*1080", "1920x", "x1080", "x", "1920x1080x2",
            "1920x1080extra", "1920 x 1080", "-1920x1080", "+1920x1080",
            "1920x-1080", "abcxdef", "1920.0x1080", "0x0", "319x240",
            "320x239", "7681x4320", "7680x4321", "7000x5000",
            "999999999999999999999x1080", "1920x999999999999999999999",
            "１２８０x７２０",
        )
        for text in bad:
            self.assertIsNone(resolution.parse_resolution(text), text)
            self.assertEqual(resolution.resolution_size(text), (1360, 768), text)

    def test_bounds_match_hook_contract(self):
        self.assertEqual((resolution.MIN_WIDTH, resolution.MIN_HEIGHT), (320, 240))
        self.assertEqual((resolution.MAX_WIDTH, resolution.MAX_HEIGHT), (7680, 4320))
        self.assertEqual(resolution.MAX_PIXELS, 7680 * 4320)
        self.assertEqual(resolution.DEFAULT, "1360x768")


class TestShippedVideoDefaults(unittest.TestCase):
    def test_ini_ships_highres_guest_patches_on(self):
        """[Video] HighResPatches defaults on so a custom size reaches the guest."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(os.path.join(root, "hook", "mkdxhook.ini"), encoding="utf-8")
        self.assertEqual(cp.getint("Video", "HighResPatches"), 1)
        self.assertEqual(cp.get("Video", "CustomResolution"), "1360x768")


class TestPlayResolution(unittest.TestCase):
    def _write_ini(self, text):
        fd, path = tempfile.mkstemp(suffix=".ini")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def test_custom_resolution_reads_video_section(self):
        ini = self._write_ini("[Video]\nCustomResolution = 1920X1080\n")
        old = play.paths.INI
        play.paths.INI = ini
        try:
            self.assertEqual(play.custom_resolution(), (1920, 1080))
        finally:
            play.paths.INI = old

    def test_custom_resolution_invalid_uses_default(self):
        ini = self._write_ini("[Video]\nCustomResolution = 99999x99999\n")
        old = play.paths.INI
        play.paths.INI = ini
        try:
            self.assertEqual(play.custom_resolution(), (1360, 768))
        finally:
            play.paths.INI = old

    def test_missing_ini_or_key_uses_default(self):
        ini = self._write_ini("[Video]\nBorderless = auto\n")
        old = play.paths.INI
        play.paths.INI = ini
        try:
            self.assertEqual(play.custom_resolution(), (1360, 768))
            play.paths.INI = os.path.join(os.path.dirname(ini), "does-not-exist.ini")
            self.assertEqual(play.custom_resolution(), (1360, 768))
        finally:
            play.paths.INI = old


if __name__ == "__main__":
    unittest.main()
