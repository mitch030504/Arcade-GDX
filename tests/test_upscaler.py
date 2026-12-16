"""Host tests for [Video] Upscaler parsing and the gamescope command line.

Pure host tests: no gamescope, no game, no Wine. The command is built by
play.gamescope_command() and only the shipped INI default is read from disk.
"""
import configparser
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agdx import play, upscaler


class TestUpscalerParse(unittest.TestCase):
    def test_defaults_and_aliases(self):
        for text in (None, "", "   ", "auto", "AUTO", "default", "none", "off"):
            self.assertEqual(upscaler.parse_upscaler(text), "off", text)
        for text in ("fsr", "FSR", "fsr1", "Fsr-1", "fsr_1", "fsr 1"):
            self.assertEqual(upscaler.parse_upscaler(text), "fsr1", text)
        self.assertEqual(upscaler.parse_upscaler("NIS"), "nis")
        self.assertEqual(upscaler.parse_upscaler(" sgsr "), "sgsr")

    def test_invalid_and_unavailable_backends_are_rejected(self):
        for text in ("fsr3", "fsr4", "dlss", "xess", "1", "on", "yes", "linear"):
            self.assertIsNone(upscaler.parse_upscaler(text), text)

    def test_filter_mapping(self):
        self.assertIsNone(upscaler.upscaler_filter("off"))
        self.assertIsNone(upscaler.upscaler_filter("nonsense"))
        self.assertEqual(upscaler.upscaler_filter("fsr1"), "fsr")
        self.assertEqual(upscaler.upscaler_filter("nis"), "nis")
        self.assertEqual(upscaler.upscaler_filter("sgsr"), "sgsr")

    def test_sharpness_bounds_and_default(self):
        self.assertEqual(upscaler.parse_sharpness(None), 2)
        self.assertEqual(upscaler.parse_sharpness(""), 2)
        self.assertEqual(upscaler.parse_sharpness("abc"), 2)
        self.assertEqual(upscaler.parse_sharpness("7"), 7)
        self.assertEqual(upscaler.parse_sharpness("-3"), 0)
        self.assertEqual(upscaler.parse_sharpness("99"), 20)
        self.assertEqual((upscaler.SHARPNESS_MIN, upscaler.SHARPNESS_MAX), (0, 20))

    def test_filter_args(self):
        self.assertEqual(upscaler.gamescope_filter_args("off", 2), [])
        self.assertEqual(upscaler.gamescope_filter_args("bogus", 2), [])
        self.assertEqual(upscaler.gamescope_filter_args("fsr1", 2),
                         ["-F", "fsr", "--sharpness", "2"])
        self.assertEqual(upscaler.gamescope_filter_args("fsr1", 99),
                         ["-F", "fsr", "--sharpness", "20"])
        self.assertEqual(upscaler.gamescope_filter_args("nis", 0),
                         ["-F", "nis", "--sharpness", "0"])
        # SGSR has no sharpness parameter in gamescope.
        self.assertEqual(upscaler.gamescope_filter_args("sgsr", 5), ["-F", "sgsr"])


class TestGamescopeCommand(unittest.TestCase):
    def test_off_keeps_the_current_command(self):
        self.assertEqual(
            play.gamescope_command((1360, 768), (2560, 1440)),
            ["gamescope", "-w", "1360", "-h", "768",
             "-W", "2560", "-H", "1440", "-f", "-S", "fit", "--"])

    def test_fsr1_adds_filter_and_sharpness(self):
        self.assertEqual(
            play.gamescope_command((1280, 720), (2560, 1440), "fsr1", 4),
            ["gamescope", "-w", "1280", "-h", "720",
             "-W", "2560", "-H", "1440",
             "-F", "fsr", "--sharpness", "4", "-f", "-S", "fit", "--"])

    def test_unknown_screen_size_still_builds(self):
        self.assertEqual(
            play.gamescope_command((1360, 768), None, "sgsr", 2),
            ["gamescope", "-w", "1360", "-h", "768",
             "-F", "sgsr", "-f", "-S", "fit", "--"])

    def test_ultrawide_keeps_aspect_preserving_fit(self):
        """21:9/32:9 render sizes still scale with -S fit (never stretched)."""
        self.assertEqual(
            play.gamescope_command((3440, 1440), (3440, 1440)),
            ["gamescope", "-w", "3440", "-h", "1440",
             "-W", "3440", "-H", "1440", "-f", "-S", "fit", "--"])
        self.assertEqual(
            play.gamescope_command((3840, 1080), (5120, 1440)),
            ["gamescope", "-w", "3840", "-h", "1080",
             "-W", "5120", "-H", "1440", "-f", "-S", "fit", "--"])


class TestUpscalerSettings(unittest.TestCase):
    def _write_ini(self, text):
        fd, path = tempfile.mkstemp(suffix=".ini")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        self.addCleanup(os.remove, path)
        return path

    def _with_ini(self, text):
        ini = self._write_ini(text)
        old = play.paths.INI
        play.paths.INI = ini
        self.addCleanup(setattr, play.paths, "INI", old)
        return ini

    def test_reads_video_section(self):
        self._with_ini("[Video]\nUpscaler = FSR1\nUpscalerSharpness = 7\n")
        self.assertEqual(play.upscaler_settings(), ("fsr1", 7))

    def test_missing_or_invalid_uses_defaults(self):
        self._with_ini("[Video]\nBorderless = auto\n")
        self.assertEqual(play.upscaler_settings(), ("off", 2))
        self._with_ini("[Video]\nUpscaler = fsr3\nUpscalerSharpness = 999\n")
        self.assertEqual(play.upscaler_settings(), ("off", 20))

    def test_missing_ini_uses_defaults(self):
        old = play.paths.INI
        play.paths.INI = os.path.join(tempfile.gettempdir(), "does-not-exist-upscaler.ini")
        self.addCleanup(setattr, play.paths, "INI", old)
        self.assertEqual(play.upscaler_settings(), ("off", 2))


class TestGamescopeFilterProbe(unittest.TestCase):
    def test_modern_gamescope_lists_filter(self):
        out = subprocess.CompletedProcess([], 0, "usage: gamescope\n  -F, --filter\n", "")
        with mock.patch.object(play.subprocess, "run", return_value=out):
            self.assertTrue(play.gamescope_filter_supported())

    def test_old_gamescope_has_no_filter(self):
        out = subprocess.CompletedProcess([], 0, "usage: gamescope\n  --fsr\n", "")
        with mock.patch.object(play.subprocess, "run", return_value=out):
            self.assertFalse(play.gamescope_filter_supported())

    def test_missing_gamescope_is_not_supported(self):
        with mock.patch.object(play.subprocess, "run", side_effect=OSError("nope")):
            self.assertFalse(play.gamescope_filter_supported())


class TestLinuxCmd(unittest.TestCase):
    """The whole launch command: game argv, gamescope prefix, honest fallback."""

    def _linux_cmd(self, up="fsr1", sharp=3, gamescope=True, filter_supported=True,
                   gamescope_opt=1):
        patches = [
            mock.patch.object(play, "link_drive"),
            mock.patch.object(play.shutil, "which",
                              side_effect=lambda name: "/usr/bin/gamescope"
                              if name == "gamescope" and gamescope else None),
            mock.patch.object(play, "option", return_value=gamescope_opt),
            mock.patch.object(play, "screen_size", return_value=(2560, 1440)),
            mock.patch.object(play, "custom_resolution", return_value=(1360, 768)),
            mock.patch.object(play, "upscaler_settings", return_value=(up, sharp)),
            mock.patch.object(play, "gamescope_filter_supported", return_value=filter_supported),
            mock.patch.object(play.paths, "wine_env", return_value={}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return play.linux_cmd()[0]

    def test_fsr1_prefixes_the_wine_command(self):
        self.assertEqual(
            self._linux_cmd(),
            ["gamescope", "-w", "1360", "-h", "768", "-W", "2560", "-H", "1440",
             "-F", "fsr", "--sharpness", "3", "-f", "-S", "fit", "--",
             "wine", play.paths.GAME_EXE])

    def test_old_gamescope_falls_back_to_linear(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd = self._linux_cmd(filter_supported=False)
        self.assertNotIn("-F", cmd)
        self.assertIn("needs a gamescope with -F/--filter", buf.getvalue())

    def test_gamescope_disabled_warns_and_keeps_plain_wine(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd = self._linux_cmd(gamescope=False)
        self.assertEqual(cmd, ["wine", play.paths.GAME_EXE])
        self.assertIn("only works under gamescope", buf.getvalue())

    def test_upscaler_off_keeps_the_current_gamescope_command(self):
        cmd = self._linux_cmd(up="off")
        self.assertNotIn("-F", cmd)
        self.assertEqual(cmd[:10], ["gamescope", "-w", "1360", "-h", "768",
                                    "-W", "2560", "-H", "1440", "-f"])


class TestShippedVideoDefaults(unittest.TestCase):
    def test_ini_ships_upscaler_off(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        cp.read(os.path.join(root, "hook", "mkdxhook.ini"), encoding="utf-8")
        self.assertEqual(cp.get("Video", "Upscaler"), "off")
        self.assertEqual(cp.getint("Video", "UpscalerSharpness"), 2)

    def test_settings_window_exposes_upscaler_controls(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "agdx", "config.py"), encoding="utf-8") as f:
            src = f.read()
        for needle in ('"Upscaler"', '"UpscalerSharpness"', "Upscaler (Linux, gamescope)",
                       "Nitidez do upscaler"):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()
