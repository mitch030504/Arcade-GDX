#!/usr/bin/env python3
"""Host tests for agdx.testmode (Test Mode operator record tooling).

Run: python3 -m unittest discover -s tests
     or python3 tests/test_testmode.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import paths, testmode as tm  # noqa: E402
from agdx.__main__ import main as cli_main  # noqa: E402


def read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def make_dir(base, *parts):
    directory = os.path.join(base, *parts)
    os.makedirs(directory, exist_ok=True)
    return directory


def write_record(directory, suffix, raw=None, record=None):
    path = os.path.join(directory, f"testmode_{suffix}.bin")
    if raw is None:
        raw = (record or tm.Record.factory()).to_bytes()
    with open(path, "wb") as handle:
        handle.write(raw)
    return path


def payload_record(version=0x10, **values):
    record = tm.Record.factory()
    record.payload[0:4] = version.to_bytes(4, "little")
    for name, value in values.items():
        record.set(name, value)
    return record


class CrcTests(unittest.TestCase):
    def test_arc_check_value(self):
        self.assertEqual(tm.crc16_arc(b"123456789"), 0xBB3D)

    def test_both_envelope_words(self):
        raw = tm.Record.factory().to_bytes()
        crc = tm.crc16_arc(raw[2:-2])
        self.assertEqual(int.from_bytes(raw[0:2], "little"), crc)
        self.assertEqual(int.from_bytes(raw[-2:], "little"), (~crc) & 0xFFFF)


class ParseTests(unittest.TestCase):
    def test_factory_roundtrip(self):
        record = tm.Record.factory()
        again = tm.Record.from_bytes(record.to_bytes())
        self.assertEqual(again.to_dict(), record.to_dict())
        self.assertEqual(again.get("version"), 0x10)

    def test_size_rejected(self):
        raw = tm.Record.factory().to_bytes()
        for bad in (raw[:-1], raw + b"\x00", b""):
            with self.assertRaises(tm.RecordError):
                tm.Record.from_bytes(bad)

    def test_header_crc_rejected(self):
        raw = bytearray(tm.Record.factory().to_bytes())
        raw[0] ^= 0xFF
        with self.assertRaises(tm.RecordError):
            tm.Record.from_bytes(bytes(raw))

    def test_tail_crc_rejected(self):
        raw = bytearray(tm.Record.factory().to_bytes())
        raw[-1] ^= 0xFF
        with self.assertRaises(tm.RecordError):
            tm.Record.from_bytes(bytes(raw))

    def test_version_rejected_even_with_valid_crc(self):
        for version in (0x0D, 0x0E, 0x0F, 0x11):
            raw = payload_record(version=version).to_bytes()
            with self.assertRaises(tm.RecordError) as ctx:
                tm.Record.from_bytes(raw)
            self.assertIn("version", str(ctx.exception))


class FieldTests(unittest.TestCase):
    def test_all_settable_fields_roundtrip(self):
        record = tm.Record.factory()
        for name, off, kind, size, lo, hi, default, *_ in tm.FIELDS:
            if kind == "raw" or name in tm.READ_ONLY_FIELDS:
                continue
            record.set(name, hi)
            self.assertEqual(record.get(name), hi, name)
        self.assertEqual(record.get("version"), 0x10)

    def test_aliases(self):
        record = tm.Record.factory()
        record.set("analog2_low", 0x1234)
        self.assertEqual(record.get("accel_center"), 0x1234)
        record.set("slot", 2)
        self.assertEqual(record.get("cabinet_id"), 2)

    def test_out_of_range_rejected(self):
        record = tm.Record.factory()
        for name, value in (("card_charge", 0), ("card_charge", 20), ("bgm_volume", 16),
                            ("cabinet_id", 4), ("language", 4), ("free_play", 2),
                            ("close_sunday", 1441)):
            with self.assertRaises(tm.RecordError, msg=name):
                record.set(name, value)

    def test_read_only_and_unknown_rejected(self):
        record = tm.Record.factory()
        for name in ("version", "unknown_18", "ip_address", "net_flag_a", "unknown_88"):
            with self.assertRaises(tm.RecordError, msg=name):
                record.set(name, 0)
        with self.assertRaises(tm.RecordError):
            record.set("nope", 1)

    def test_edit_preserves_every_other_byte(self):
        raw = tm.Record.factory().to_bytes()
        record = tm.Record.from_bytes(raw)
        record.set("card_charge", 7)
        out = record.to_bytes()
        self.assertEqual(out[0x12:0x16], (7).to_bytes(4, "little"))
        changed = [i for i in range(tm.SIZE) if out[i] != raw[i]]
        for index in changed:
            self.assertTrue(index in (0, 1, 0xA6, 0xA7) or 0x12 <= index <= 0x15,
                            f"unexpected changed byte {index:#04x}")
        self.assertEqual(tm.Record.from_bytes(out).get("card_charge"), 7)

    def test_text_helpers(self):
        record = tm.Record.factory()
        record.set("language", 1)
        self.assertEqual(record.text("language"), "English")
        self.assertEqual(record.text("ip_address"), "192.168.0.0")
        self.assertEqual(tm.dotted(tm.parse_dotted("10.9.8.7")), "10.9.8.7")
        with self.assertRaises(tm.RecordError):
            tm.parse_dotted("10.9.8.256")


class SelectionTests(unittest.TestCase):
    def test_largest_suffix_wins_not_mtime(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "FTestMode")
            for suffix in (2, 10, 9):
                write_record(directory, suffix)
            for name in ("testmode_x.bin", "other_99.bin", "testmode_11.bin.bak"):
                with open(os.path.join(directory, name), "wb") as handle:
                    handle.write(b"\x00" * tm.SIZE)
            rows = tm.candidates(directory)
            self.assertEqual([r.suffix for r in rows], [10, 9, 2])
            self.assertEqual(tm.newest(directory).suffix, 10)
            self.assertEqual(tm.newest_valid(directory).suffix, 10)

    def test_bad_crc_and_size_are_flagged_but_still_listed(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "FTestMode")
            good = tm.Record.factory().to_bytes()
            write_record(directory, 5, raw=good)
            bad = bytearray(good)
            bad[3] ^= 0xFF
            write_record(directory, 4, raw=bytes(bad))
            write_record(directory, 3, raw=good[:-1])
            rows = tm.candidates(directory)
            self.assertEqual([(r.suffix, r.crc_ok) for r in rows],
                             [(5, True), (4, False), (3, False)])
            self.assertEqual(tm.newest_valid(directory).suffix, 5)

    def test_locate_prefers_f_then_g(self):
        with tempfile.TemporaryDirectory() as base:
            f_dir = make_dir(base, "FTestMode")
            g_dir = make_dir(base, "GTestMode")
            write_record(g_dir, 99)
            directory, row = tm.locate(base)
            self.assertEqual((directory, row.suffix), (g_dir, 99))
            write_record(f_dir, 1)
            directory, row = tm.locate(base)
            self.assertEqual((directory, row.suffix), (f_dir, 1))
            os.remove(os.path.join(f_dir, "testmode_1.bin"))
            directory, row = tm.locate(base)
            self.assertEqual((directory, row.suffix), (g_dir, 99))

    def test_locate_accepts_launcher_drive_layout(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "F", "TestMode")
            write_record(directory, 7)
            found_dir, row = tm.locate(base)
            self.assertEqual(found_dir, directory)
            self.assertEqual(row.suffix, 7)

    def test_default_dirs_are_the_f_and_g_drives(self):
        self.assertEqual(tm.default_dirs(),
                         [os.path.join(paths.SAVES_F, "TestMode"),
                          os.path.join(paths.SAVES_G, "TestMode")])


class BackupTests(unittest.TestCase):
    def test_backup_is_byte_exact_and_outside_the_glob(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "F", "TestMode")
            path = write_record(directory, 5)
            original = read_bytes(path)
            target = tm.backup(path)
            self.assertFalse(target.startswith(directory + os.sep))
            self.assertEqual(os.path.dirname(target),
                             os.path.join(base, "F", "TestMode-backup"))
            self.assertEqual(read_bytes(target), original)
            # a second backup never overwrites the first
            second = tm.backup(path)
            self.assertNotEqual(second, target)
            self.assertEqual(read_bytes(second), original)

    def test_backup_refuses_the_record_directory(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            with self.assertRaises(tm.RecordError):
                tm.backup(path, directory)


class WriteTests(unittest.TestCase):
    def test_atomic_write_leaves_only_the_target(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, "testmode_1.bin")
            record = tm.Record.factory()
            record.set("free_play", 1)
            tm.safe_write(record, path)
            self.assertEqual(os.listdir(base), ["testmode_1.bin"])
            self.assertEqual(tm.Record.from_file(path).get("free_play"), 1)

    def test_write_preserves_mode(self):
        with tempfile.TemporaryDirectory() as base:
            path = os.path.join(base, "testmode_1.bin")
            tm.safe_write(tm.Record.factory(), path)
            os.chmod(path, 0o640)
            tm.safe_write(tm.Record.factory(), path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)


class EditTests(unittest.TestCase):
    def test_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            before = read_bytes(path)
            result = tm.edit(path, ["card_charge=9"])
            self.assertFalse(result["written"])
            self.assertTrue(result["changed"])
            self.assertEqual(read_bytes(path), before)
            self.assertFalse(os.path.exists(os.path.join(base, "TestMode-backup")))

    def test_write_backs_up_first_then_edits(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            before = read_bytes(path)
            result = tm.edit(path, ["card_charge=9"], write=True)
            self.assertTrue(result["written"])
            self.assertTrue(os.path.exists(result["backup"]))
            self.assertEqual(read_bytes(result["backup"]), before)
            self.assertEqual(tm.Record.from_file(path).get("card_charge"), 9)

    def test_write_refuses_a_shadowed_record(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            old = write_record(directory, 9)
            write_record(directory, 10)
            with self.assertRaises(tm.RecordError):
                tm.edit(old, ["card_charge=9"], write=True)
            self.assertEqual(tm.Record.from_file(old).get("card_charge"), 3)
            result = tm.edit(old, ["card_charge=9"], write=True, allow_shadowed=True)
            self.assertTrue(result["written"])

    def test_new_writes_max_plus_one(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 9)
            result = tm.edit(path, ["card_charge=9"], new=True)
            self.assertEqual(os.path.basename(result["target"]), "testmode_10.bin")
            self.assertEqual(tm.Record.from_file(result["target"]).get("card_charge"), 9)
            self.assertEqual(tm.Record.from_file(path).get("card_charge"), 3)

    def test_language_is_guarded(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            with self.assertRaises(tm.RecordError) as ctx:
                tm.edit(path, ["language=1"], write=True)
            self.assertIn("language=0", str(ctx.exception))
            self.assertEqual(tm.Record.from_file(path).get("language"), 0)
            result = tm.edit(path, ["language=1"], write=True, force_language=True)
            self.assertTrue(result["written"])
            self.assertEqual(tm.Record.from_file(path).get("language"), 1)

    def test_invalid_record_is_not_edited(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            raw = bytearray(read_bytes(path))
            raw[0x72:0x76] = (9).to_bytes(4, "little")   # cabinet_id out of range
            crc = tm.crc16_arc(bytes(raw[2:-2]))
            raw[0:2] = crc.to_bytes(2, "little")
            raw[-2:] = ((~crc) & 0xFFFF).to_bytes(2, "little")
            with open(path, "wb") as handle:
                handle.write(bytes(raw))
            with self.assertRaises(tm.RecordError):
                tm.edit(path, ["card_charge=9"], write=True)


class VerifyTests(unittest.TestCase):
    def test_valid_factory_report(self):
        report = tm.verify_bytes(tm.Record.factory().to_bytes())
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["version"], 0x10)
        self.assertTrue(any(i["code"] == "ic_vendor" for i in report["info"]))

    def test_language_boot_trap_is_a_warning(self):
        record = tm.Record.factory()
        record.set("language", 1)
        report = tm.verify_bytes(record.to_bytes())
        self.assertTrue(report["ok"])
        self.assertEqual(report["warnings"][0]["code"], "language_boot_trap")
        self.assertIn("language=0", report["warnings"][0]["message"])

    def test_language_zero_has_no_warning(self):
        report = tm.verify_bytes(tm.Record.factory().to_bytes())
        self.assertFalse([w for w in report["warnings"] if w["code"] == "language_boot_trap"])

    def test_range_error(self):
        record = tm.Record.factory()
        record.payload[0x70:0x74] = (9).to_bytes(4, "little")
        report = tm.verify_bytes(record.to_bytes())
        self.assertFalse(report["ok"])
        self.assertTrue(any(e["code"] == "range" and e.get("field") == "cabinet_id"
                            for e in report["errors"]))

    def test_migratable_version(self):
        report = tm.verify_bytes(payload_record(version=0x0E).to_bytes())
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"][0]["code"], "migratable")

    def test_bad_crc_reports_both_codes(self):
        raw = bytearray(tm.Record.factory().to_bytes())
        raw[0] ^= 0xFF
        raw[-1] ^= 0xFF
        report = tm.verify_bytes(bytes(raw))
        codes = {e["code"] for e in report["errors"]}
        self.assertEqual(codes, {"crc_header", "crc_tail"})

    def test_size_report(self):
        report = tm.verify_bytes(b"\x00" * 10)
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"][0]["code"], "size")


class CliTests(unittest.TestCase):
    def test_list_verify_backup_edit(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            backup_dir = os.path.join(base, "backup")

            self.assertEqual(cli_main(["testmode", "list", directory]), 0)
            self.assertEqual(cli_main(["testmode", "verify", path]), 0)
            bad = bytearray(read_bytes(path))
            bad[0] ^= 0xFF
            bad_path = write_record(directory, 2, raw=bytes(bad))
            self.assertEqual(cli_main(["testmode", "verify", bad_path]), 1)
            os.remove(bad_path)

            self.assertEqual(cli_main(["testmode", "backup", path, "--out", backup_dir]), 0)
            self.assertEqual(len(os.listdir(backup_dir)), 1)

            self.assertEqual(cli_main(["testmode", "edit", path, "--set", "card_charge=6"]), 0)
            self.assertEqual(tm.Record.from_file(path).get("card_charge"), 3)
            self.assertEqual(cli_main(["testmode", "edit", path, "--set", "card_charge=6",
                                       "--write", "--backup-dir", backup_dir]), 0)
            self.assertEqual(tm.Record.from_file(path).get("card_charge"), 6)
            self.assertEqual(len(os.listdir(backup_dir)), 2)

    def test_edit_refuses_bad_value(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            self.assertEqual(cli_main(["testmode", "edit", path, "--set", "cabinet_id=7",
                                       "--write"]), 1)
            self.assertEqual(tm.Record.from_file(path).get("cabinet_id"), 0)

    def test_list_json(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            write_record(directory, 3)
            write_record(directory, 4)
            import io
            import contextlib
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli_main(["testmode", "list", directory, "--json"]), 0)
            data = json.loads(out.getvalue())
            self.assertEqual([c["suffix"] for c in data[0]["candidates"]], [4, 3])
            self.assertTrue(data[0]["candidates"][0]["selected"])

    def test_run_py_smoke(self):
        with tempfile.TemporaryDirectory() as base:
            directory = make_dir(base, "TestMode")
            path = write_record(directory, 1)
            proc = subprocess.run(
                [sys.executable, os.path.join(ROOT, "run.py"), "testmode", "verify", path],
                cwd=ROOT, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("OK", proc.stdout)
            self.assertIn("CRC", proc.stdout)


class DocumentationTests(unittest.TestCase):
    def test_language_and_ic_vendor_are_documented(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as handle:
            readme = handle.read()
        self.assertIn("language=1", readme)
        self.assertIn("+0x1A", readme)
        self.assertIn("data_en", readme)
        self.assertIn("0x601EC0", readme)
        doc = tm.__doc__ or ""
        self.assertIn("language", doc)
        self.assertIn("+0x1A", doc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
