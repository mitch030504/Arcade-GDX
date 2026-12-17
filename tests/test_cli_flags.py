"""Host tests for the launcher switches (--startMinimized, --emuonly).

No game is started: play()/gui.main() are replaced, so only the parsing and
the flow decision are checked.

Run: python3 -m unittest discover -s tests
     or python3 tests/test_cli_flags.py
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import __main__ as cli  # noqa: E402
from agdx import paths  # noqa: E402


def settings(**values):
    return lambda key, default="": values.get(key, default)


class LaunchOptionsTests(unittest.TestCase):
    def test_switches_are_popped_anywhere(self):
        argv = ["--lang=en", "--startMinimized", "--play", "--emuonly", "--profile=x"]
        self.assertEqual(cli.launch_options(argv, settings()), (True, True))
        self.assertEqual(argv, ["--lang=en", "--play", "--profile=x"])

    def test_absent_switches_are_off(self):
        argv = ["--play"]
        self.assertEqual(cli.launch_options(argv, settings()), (False, False))
        self.assertEqual(argv, ["--play"])

    def test_ini_defaults_apply_without_switches(self):
        self.assertEqual(
            cli.launch_options([], settings(StartMinimized="1", EmuOnly="1")), (True, True))

    def test_switch_wins_over_ini_off(self):
        self.assertEqual(
            cli.launch_options(["--startMinimized", "--emuonly"],
                               settings(StartMinimized="0", EmuOnly="0")), (True, True))

    def test_only_1_enables_an_ini_default(self):
        for value in ("yes", "true", "2", "-1", ""):
            with self.subTest(value=value):
                self.assertEqual(
                    cli.launch_options([], settings(StartMinimized=value, EmuOnly=value)),
                    (False, False))


class MainFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agdx-cli-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = mock.patch.object(paths, "DATA", os.path.join(self.tmp, "data"))
        self.data.start()
        self.addCleanup(self.data.stop)
        self.carry = mock.patch.object(paths, "carry_over", return_value=None)
        self.carry.start()
        self.addCleanup(self.carry.stop)
        patcher = mock.patch("agdx.prepare.setting", return_value="0")
        self.setting = patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, argv):
        return cli.main(list(argv))

    def test_emuonly_runs_the_game_without_the_window(self):
        with mock.patch("agdx.prepare.is_built", return_value=True), \
                mock.patch("agdx.play.play", return_value=0) as play, \
                mock.patch("agdx.gui.main") as gui:
            self.assertEqual(self.main(["--emuonly"]), 0)
        play.assert_called_once()
        gui.assert_not_called()

    def test_emuonly_refuses_when_not_built(self):
        err = io.StringIO()
        with mock.patch("agdx.prepare.is_built", return_value=False), \
                mock.patch("agdx.play.play") as play, \
                mock.patch("agdx.gui.main") as gui, redirect_stderr(err):
            self.assertEqual(self.main(["--emuonly"]), 2)
        play.assert_not_called()
        gui.assert_not_called()
        self.assertIn("--emuonly", err.getvalue())

    def test_emuonly_can_come_from_the_ini(self):
        self.setting.side_effect = lambda key, default="": "1" if key == "EmuOnly" else default
        with mock.patch("agdx.prepare.is_built", return_value=True), \
                mock.patch("agdx.play.play", return_value=0) as play, \
                mock.patch("agdx.gui.main") as gui:
            self.assertEqual(self.main([]), 0)
        play.assert_called_once()
        gui.assert_not_called()

    def test_startminimized_reaches_the_window(self):
        with mock.patch("agdx.gui.main", return_value=0) as gui:
            self.assertEqual(self.main(["--startMinimized"]), 0)
        gui.assert_called_once_with(start_minimized=True)

    def test_window_is_normal_without_the_switch(self):
        with mock.patch("agdx.gui.main", return_value=0) as gui:
            self.assertEqual(self.main([]), 0)
        gui.assert_called_once_with(start_minimized=False)

    def test_startminimized_still_applies_when_play_falls_back_to_the_window(self):
        with mock.patch("agdx.play.play", return_value=None), \
                mock.patch("agdx.gui.main", return_value=0) as gui:
            self.assertEqual(self.main(["--play", "--startMinimized"]), 0)
        gui.assert_called_once_with(start_minimized=True)

    def test_switches_are_not_passed_to_the_game(self):
        with mock.patch("agdx.prepare.is_built", return_value=True), \
                mock.patch("agdx.play.play", return_value=0) as play, \
                mock.patch("agdx.gui.main") as gui:
            self.assertEqual(self.main(["--play", "--startMinimized", "--emuonly"]), 0)
        gui.assert_not_called()
        _lang, extra = play.call_args.args
        self.assertEqual(extra, [])

    def test_startminimized_has_no_effect_with_emuonly(self):
        with mock.patch("agdx.prepare.is_built", return_value=True), \
                mock.patch("agdx.play.play", return_value=0), \
                mock.patch("agdx.gui.main") as gui:
            self.assertEqual(self.main(["--emuonly", "--startMinimized"]), 0)
        gui.assert_not_called()


if __name__ == "__main__":
    unittest.main()
