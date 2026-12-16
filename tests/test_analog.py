#!/usr/bin/env python3
"""Host tests for agdx.analog (loader INI <-> Test Mode Analog page values).

Run: python3 -m unittest discover -s tests
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import analog, testmode as tm  # noqa: E402


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = analog.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class ValueTests(unittest.TestCase):
    def test_factory_is_the_cabinet_record(self):
        values = analog.factory()
        self.assertEqual(values["WheelCenter"], 0x7FFF)
        self.assertEqual(values["WheelMax"], 0xF000)
        self.assertEqual(values["AccelCenter"], 0xA000)
        self.assertEqual(values["AccelMax"], 0xD000)
        self.assertEqual(values["BrakeCenter"], 0xA000)
        self.assertEqual(values["BrakeMax"], 0xD000)

    def test_field_accepts_ini_and_record_names(self):
        self.assertEqual(analog.field("wheel_max")[1], "WheelMax")
        self.assertEqual(analog.field("WheelMax")[1], "WheelMax")
        self.assertEqual(analog.field("ACCEL_CENTER")[0], "accel_center")
        with self.assertRaises(ValueError):
            analog.field("nope")

    def test_parse_value(self):
        self.assertEqual(analog.parse_value("0xF000"), 0xF000)
        self.assertEqual(analog.parse_value(" 57344 "), 57344)
        self.assertEqual(analog.parse_value("0"), 0)
        self.assertEqual(analog.parse_value(65535), 65535)
        for bad in ("65536", "-1", "junk", "", "12x"):
            with self.assertRaises(ValueError, msg=bad):
                analog.parse_value(bad)


class IniTests(unittest.TestCase):
    SAMPLE = (
        "; header comment\n"
        "[General]\n"
        "PreferWheel = 1\n"
        "\n"
        "[Analog]\n"
        "; calibration comment\n"
        "WheelCenter = 32767\n"
        "WheelMax = 61440 ; inline note\n"
        "DeadzonePercent = 12\n"
        "\n"
        "[Video]\n"
        "VSync = 1\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ini = os.path.join(self.tmp.name, "mkdxhook.ini")
        with open(self.ini, "w", encoding="utf-8") as handle:
            handle.write(self.SAMPLE)

    def test_read(self):
        values = analog.read_ini(self.ini)
        self.assertEqual(values, {"WheelCenter": 32767, "WheelMax": 61440})

    def test_read_missing_or_invalid(self):
        self.assertEqual(analog.read_ini(os.path.join(self.tmp.name, "nope.ini")), {})
        with open(self.ini, "a", encoding="utf-8") as handle:
            handle.write("[Analog]\nWheelCenter = 99999\n")
        # The invalid later duplicate is ignored; the first valid value stays.
        self.assertEqual(analog.read_ini(self.ini),
                         {"WheelCenter": 32767, "WheelMax": 61440})

    def test_write_preserves_everything_else(self):
        analog.write_ini(self.ini, {"WheelCenter": 0x8000, "WheelMax": 0xE800})
        with open(self.ini, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("; header comment", text)
        self.assertIn("; calibration comment", text)
        self.assertIn("WheelCenter = 32768", text)
        self.assertIn("WheelMax = 59392 ; inline note", text)
        self.assertIn("DeadzonePercent = 12", text)
        self.assertIn("[Video]", text)
        self.assertEqual(analog.read_ini(self.ini)["WheelMax"], 0xE800)

    def test_write_adds_missing_key_and_section(self):
        analog.write_ini(self.ini, {"AccelMax": 0xE000})
        with open(self.ini, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("AccelMax = 57344", text)
        self.assertLess(text.index("AccelMax"), text.index("[Video]"))
        os.unlink(self.ini)
        analog.write_ini(self.ini, {"BrakeMax": 0xE100})
        with open(self.ini, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("[Analog]", text)
        self.assertEqual(analog.read_ini(self.ini), {"BrakeMax": 0xE100})

    def test_write_removes_with_none(self):
        analog.write_ini(self.ini, {"WheelMax": None})
        with open(self.ini, encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("WheelMax", text)
        self.assertIn("WheelCenter", text)


class RecordTests(unittest.TestCase):
    def test_from_record(self):
        record = tm.Record.factory()
        record.set("wheel_center", 0x8000)
        record.set("brake_max", 0xE100)
        values = analog.from_record(record)
        self.assertEqual(values["WheelCenter"], 0x8000)
        self.assertEqual(values["BrakeMax"], 0xE100)
        self.assertEqual(values["AccelCenter"], 0xA000)

    def test_newest_record_finds_the_guest_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = os.path.join(tmp, "F", "TestMode")
            os.makedirs(directory)
            record = tm.Record.factory()
            record.set("accel_max", 0xE000)
            path = os.path.join(directory, "testmode_42.bin")
            with open(path, "wb") as handle:
                handle.write(record.to_bytes())
            found_path, found = analog.newest_record(tmp)
            self.assertEqual(found_path, path)
            self.assertEqual(found.get("accel_max"), 0xE000)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ini = os.path.join(self.tmp.name, "mkdxhook.ini")
        with open(self.ini, "w", encoding="utf-8") as handle:
            handle.write("[Analog]\nWheelCenter = 32767\n")
        self.record = os.path.join(self.tmp.name, "testmode_7.bin")
        record = tm.Record.factory()
        record.set("wheel_max", 0xE800)
        with open(self.record, "wb") as handle:
            handle.write(record.to_bytes())

    def test_set_is_a_dry_run_without_write(self):
        code, out, _ = run_cli("set", "wheel_max=0xE800", "--ini", self.ini)
        self.assertEqual(code, 0)
        self.assertIn("would set WheelMax", out)
        self.assertNotIn("WheelMax", analog.read_ini(self.ini))

    def test_set_writes(self):
        code, _, _ = run_cli("set", "wheel_max=0xE800", "--ini", self.ini, "--write")
        self.assertEqual(code, 0)
        self.assertEqual(analog.read_ini(self.ini)["WheelMax"], 0xE800)

    def test_from_record_dry_run_and_write(self):
        code, out, _ = run_cli("from-record", self.record, "--ini", self.ini)
        self.assertEqual(code, 0)
        self.assertIn("would set WheelMax", out)
        code, _, _ = run_cli("from-record", self.record, "--ini", self.ini, "--write")
        self.assertEqual(code, 0)
        values = analog.read_ini(self.ini)
        self.assertEqual(values["WheelMax"], 0xE800)
        self.assertEqual(values["WheelCenter"], 0x7FFF)
        self.assertEqual(values["BrakeMax"], 0xD000)

    def test_show(self):
        code, out, _ = run_cli("show", "--ini", self.ini, "--record", self.record)
        self.assertEqual(code, 0)
        self.assertIn("WheelCenter", out)
        self.assertIn("record", out)

    def test_clear(self):
        code, _, _ = run_cli("clear", "--ini", self.ini, "--write")
        self.assertEqual(code, 0)
        self.assertEqual(analog.read_ini(self.ini), {})

    def test_bad_assignment(self):
        code, _, err = run_cli("set", "nope=1", "--ini", self.ini)
        self.assertEqual(code, 1)
        self.assertIn("unknown analog field", err)
        code, _, err = run_cli("set", "wheel_max=70000", "--ini", self.ini)
        self.assertEqual(code, 1)
        self.assertIn("outside", err)


if __name__ == "__main__":
    unittest.main()
