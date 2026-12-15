#!/usr/bin/env python3
"""Test Mode operator record (testmode_<time64>.bin): find, verify, back up, edit.

The game keeps the cabinet operator settings in ``F:/TestMode/testmode.bin``,
but the file layer globs ``testmode_*`` and opens the file with the **largest
numeric suffix**, strips the 4-byte CRC envelope and verifies CRC-16/ARC over
the middle 164 bytes. Every operator-menu save writes a *new*
``testmode_<time64>.bin``; an older file edited by hand is silently ignored.

This module is the launcher-side tool for that contract (stdlib only):

    list    show testmode_*.bin in the guest's selection order
    verify  check size, version, CRC and field ranges; describe the record
    backup  copy the selected record outside the guest's testmode_* glob
    edit    set validated fields; dry-run by default, atomic write with --write

Design rules:

* only 168-byte files are records; the payload version must be 0x10;
* the two CRC words are always checked on read and recomputed on write;
* field ranges are checked; read-only and unknown names are refused;
* every byte that is not the edited field is preserved verbatim;
* a backup is written *before* any edit, never inside the guest glob;
* writes are atomic (temp file + os.replace in the same directory).

Two operator facts are part of the contract:

* ``language`` (+0x17): only ``0`` (Japanese) boots. ``1`` (English) selects
  the shipped ``data_en`` layer, a reduced dataset (2 of 7 fonts, 1.14 %
  translated), and the guest exits before the front end. The English fan mod
  is the only complete English path.
* ``ic_vendor`` (+0x1A): the loader clears the runtime IC-vendor copy at
  ``0x601EC0`` when ``[General] DisableCardVender=1``; it no longer rewrites
  this record byte, so the operator's Game-page value survives and applies on
  the next boot.

The record is read once at boot, so an edit takes effect on the next launch,
and it must not be edited while the game is running.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import namedtuple

from . import paths

SIZE = 168
PAYLOAD = 164
FILE_PAYLOAD_OFF = 2
FILE_END = FILE_PAYLOAD_OFF + PAYLOAD          # 0xA6
VERSION = 0x10
MIGRATABLE = (0x0E, 0x0F)
NAME_RE = re.compile(r"^testmode_(\d+)\.bin$")

# (name, struct offset, kind, size, lo, hi, default, group, label, note)
# file offset = struct offset + 2. kind: u8 | u32 | ipv4 | raw.
FIELDS = [
    ("version",          0x00, "u32",  4, 0x10, 0x10, 0x10, "meta", "record version", "read-only; 0x0E/0x0F are migrated by the guest, <=0x0D rejected"),
    ("credits",          0x04, "u32",  4, 0, 999999999, 1, "coin", "remaining credits", "Coin page confirm forces 1; copied to the credit object"),
    ("game_charge",      0x08, "u32",  4, 1, 19, 2, "coin", "game charge (credits)", "Coin row 2"),
    ("continue_charge",  0x0C, "u32",  4, 1, 19, 2, "coin", "continue charge (credits)", "Coin row 3"),
    ("card_charge",      0x10, "u32",  4, 1, 19, 3, "coin", "card charge (credits)", "Coin row 1"),
    ("free_play",        0x14, "u8",   1, 0, 1, 0, "coin", "free play", "Coin row 4 ON/OFF"),
    ("unknown_15",       0x15, "u8",   1, 0, 0, 0, "other", "reserved 0x15", "read-only, zero"),
    ("unknown_16",       0x16, "u8",   1, 0, 0, 0, "other", "reserved 0x16", "read-only, zero"),
    ("language",         0x17, "u8",   1, 0, 3, 0, "other", "language", "0 Japanese, 1 English, 2 Portuguese, 3 Spanish; only 0 boots (see module docstring)"),
    ("unknown_18",       0x18, "u8",   1, 0, 1, 1, "other", "unknown 0x18", "read-only; factory 1, shipped 0, no confirmed reader"),
    ("ic_rw",            0x19, "u8",   1, 0, 1, 1, "game", "IC card R/W use", "Game row 2"),
    ("ic_vendor",        0x1A, "u8",   1, 0, 1, 1, "game", "IC card vendor use", "Game row 3; the loader clears the runtime copy at 0x601EC0 and preserves this byte"),
    ("ffb",              0x1B, "u8",   1, 0, 1, 1, "game", "handle reaction force (FFB)", "Game row 4"),
    ("namcam",           0x1C, "u8",   1, 0, 1, 1, "game", "NamCam camera use", "Game row 5; also the QR camera enable"),
    ("bgm_volume",       0x20, "u32",  4, 0, 15, 10, "sound", "game volume", "Sound page row 1"),
    ("se_volume",        0x24, "u32",  4, 0, 15, 10, "sound", "attract volume", "Sound page row 2"),
    ("wheel_center",     0x28, "u32",  4, 0, 0xFFFF, 0x7FFF, "analog", "steering centre", "analog calibration"),
    ("wheel_max",        0x2C, "u32",  4, 0, 0xFFFF, 0xF000, "analog", "steering full-scale end", ""),
    ("accel_center",     0x30, "u32",  4, 0, 0xFFFF, 0xA000, "analog", "accelerator rest position", "alias analog2_low"),
    ("accel_max",        0x34, "u32",  4, 0, 0xFFFF, 0xD000, "analog", "accelerator full-press end", "alias analog2_high"),
    ("brake_center",     0x38, "u32",  4, 0, 0xFFFF, 0xA000, "analog", "brake rest position", "alias analog3_low"),
    ("brake_max",        0x3C, "u32",  4, 0, 0xFFFF, 0xD000, "analog", "brake full-press end", "alias analog3_high"),
    ("unknown_40",       0x40, "u32",  4, 0, 0xFFFFFFFF, 0, "other", "unknown 0x40", "read-only, zero"),
    ("unknown_44",       0x44, "u32",  4, 0, 0xFFFFFFFF, 0, "other", "unknown 0x44", "read-only, zero"),
    ("closing_mode",     0x48, "u32",  4, 0, 2, 0, "closing", "closing-time mode", "0 none, 1 per weekday, 2 same time daily"),
    ("closing_daily",    0x4C, "u32",  4, 0, 1440, 1440, "closing", "daily closing minute", "used when closing_mode == 2"),
    ("close_sunday",     0x50, "u32",  4, 0, 1440, 1440, "closing", "Sunday closing minute", "used when closing_mode == 1"),
    ("close_monday",     0x54, "u32",  4, 0, 1440, 1440, "closing", "Monday closing minute", ""),
    ("close_tuesday",    0x58, "u32",  4, 0, 1440, 1440, "closing", "Tuesday closing minute", ""),
    ("close_wednesday",  0x5C, "u32",  4, 0, 1440, 1440, "closing", "Wednesday closing minute", ""),
    ("close_thursday",   0x60, "u32",  4, 0, 1440, 1440, "closing", "Thursday closing minute", ""),
    ("close_friday",     0x64, "u32",  4, 0, 1440, 1440, "closing", "Friday closing minute", ""),
    ("close_saturday",   0x68, "u32",  4, 0, 1440, 1440, "closing", "Saturday closing minute", ""),
    ("lan_group",        0x6C, "u32",  4, 0, 0xFFFF, 0, "net", "LAN group", "authoritative when NET_USE_LAN=TRUE"),
    ("cabinet_id",       0x70, "u32",  4, 0, 3, 0, "net", "cabinet / board ID", "0-based LAN slot; unique IDs for LAN"),
    ("net_flag_a",       0x74, "u8",   1, 0, 1, 1, "net", "network flag A", "read-only; no reader located"),
    ("net_flag_b",       0x75, "u8",   1, 0, 1, 1, "net", "network flag B", "read-only; no reader located"),
    ("ip_address",       0x78, "ipv4", 4, 0, 0xFFFFFFFF, 0xC0A80000, "net", "IPv4 address", "read-only; the guest uses NetConfig.csv"),
    ("netmask",          0x7C, "ipv4", 4, 0, 0xFFFFFFFF, 0xFFFFFF00, "net", "IPv4 netmask", "read-only"),
    ("gateway",          0x80, "ipv4", 4, 0, 0xFFFFFFFF, 0xC0A80000, "net", "IPv4 gateway", "read-only"),
    ("dns",              0x84, "ipv4", 4, 0, 0xFFFFFFFF, 0xC0A80000, "net", "IPv4 DNS", "read-only"),
    ("unknown_88",       0x88, "raw",  20, 0, 0, 0, "other", "unknown 0x88..0x9B", "read-only; preserve verbatim"),
    ("unknown_9c",       0x9C, "u32",  4, 0, 0xFFFFFFFF, 0, "other", "unknown 0x9C", "read-only"),
    ("offline_mode",     0xA0, "u8",   1, 0, 1, 0, "other", "offline operation mode", "gates Test Mode entry"),
]

FIELD_BY_NAME = {f[0]: f for f in FIELDS}
FIELD_ALIASES = {
    "analog2_low": "accel_center",
    "analog2_high": "accel_max",
    "analog3_low": "brake_center",
    "analog3_high": "brake_max",
    "board_id": "cabinet_id",
    "slot": "cabinet_id",
    "bgm": "bgm_volume",
    "se": "se_volume",
}
for _alias, _target in FIELD_ALIASES.items():
    FIELD_BY_NAME.setdefault(_alias, FIELD_BY_NAME[_target])
READ_ONLY_FIELDS = {
    "version", "unknown_15", "unknown_16", "unknown_18", "unknown_40",
    "unknown_44", "net_flag_a", "net_flag_b", "ip_address", "netmask",
    "gateway", "dns", "unknown_88", "unknown_9c",
}

LANGUAGES = {0: "Japanese", 1: "English", 2: "Portuguese", 3: "Spanish"}
CLOSING_MODES = {0: "disabled", 1: "weekday", 2: "daily"}

LANGUAGE_BOOT_TRAP = (
    "language={value} is not usable: only language=0 (Japanese) boots. The shipped "
    "data_en layer is a reduced dataset (2 of 7 fonts, 1.14% translated), so the guest "
    "aborts before the front end. Set language=0; the English fan mod is the only "
    "complete English path."
)
IC_VENDOR_NOTE = (
    "ic_vendor (+0x1A) is the operator's Game-page setting. With "
    "[General] DisableCardVender=1 the loader clears the runtime IC-vendor copy at "
    "0x601EC0; it does not rewrite this byte, so an edit applies on the next boot."
)

Candidate = namedtuple("Candidate", "suffix path size crc_ok")


class RecordError(ValueError):
    pass


# ---------------------------------------------------------------------------
# codec
# ---------------------------------------------------------------------------

def crc16_arc(data: bytes) -> int:
    """CRC-16/ARC (poly 0xA001 reflected, init 0, xorout 0)."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc & 0xFFFF


def _get(data, off, kind, size):
    if kind == "u8":
        return data[off]
    if kind == "raw":
        return int.from_bytes(data[off:off + size], "big")
    return int.from_bytes(data[off:off + 4], "little")


def _put(buf, off, kind, size, value):
    if kind == "raw":
        raise RecordError("raw field is not settable")
    if kind == "u8":
        buf[off] = value & 0xFF
    elif kind == "ipv4":
        buf[off:off + 4] = (value & 0xFFFFFFFF).to_bytes(4, "little")
    else:
        buf[off:off + 4] = (value & 0xFFFFFFFF).to_bytes(4, "little")


def dotted(value):
    return ".".join(str((value >> shift) & 0xFF) for shift in (24, 16, 8, 0))


def parse_dotted(text):
    parts = text.split(".")
    if len(parts) != 4:
        raise RecordError(f"IPv4 needs four octets: {text!r}")
    value = 0
    for part in parts:
        try:
            octet = int(part, 10)
        except ValueError:
            raise RecordError(f"bad IPv4 octet: {part!r}")
        if not 0 <= octet <= 255:
            raise RecordError(f"IPv4 octet out of range: {part!r}")
        value = (value << 8) | octet
    return value


class Record:
    """A 164-byte TestMode payload with its 2+164+2 file envelope."""

    def __init__(self, payload):
        if len(payload) != PAYLOAD:
            raise RecordError(f"payload must be {PAYLOAD} bytes, got {len(payload)}")
        self.payload = bytearray(payload)

    @classmethod
    def from_file(cls, path):
        with open(path, "rb") as handle:
            return cls.from_bytes(handle.read(), path)

    @classmethod
    def from_bytes(cls, raw, where="<bytes>"):
        if len(raw) != SIZE:
            raise RecordError(f"{where}: expected {SIZE} bytes, got {len(raw)}")
        head = int.from_bytes(raw[0:2], "little")
        tail = int.from_bytes(raw[FILE_END:FILE_END + 2], "little")
        body = raw[FILE_PAYLOAD_OFF:FILE_END]
        crc = crc16_arc(body)
        if head != crc:
            raise RecordError(f"{where}: header CRC {head:#06x} != computed {crc:#06x}")
        if tail != ((~crc) & 0xFFFF):
            raise RecordError(f"{where}: tail CRC {tail:#06x} is not ~{crc:#06x}")
        record = cls(body)
        version = record.get("version")
        if version != VERSION:
            raise RecordError(f"{where}: payload version {version:#x}, expected {VERSION:#x}")
        return record

    @classmethod
    def factory(cls):
        payload = bytearray(PAYLOAD)
        for name, off, kind, size, lo, hi, default, *_ in FIELDS:
            if kind != "raw":
                _put(payload, off, kind, size, default)
        return cls(bytes(payload))

    def to_bytes(self):
        crc = crc16_arc(bytes(self.payload))
        return (crc.to_bytes(2, "little") + bytes(self.payload)
                + ((~crc) & 0xFFFF).to_bytes(2, "little"))

    def get(self, name):
        field = self._field(name)
        return _get(self.payload, field[1], field[2], field[3])

    def text(self, name):
        field = self._field(name)
        value = self.get(name)
        if name == "language":
            return LANGUAGES.get(value, f"?{value}")
        if name == "closing_mode":
            return CLOSING_MODES.get(value, f"?{value}")
        if field[2] == "ipv4":
            return dotted(value)
        if field[2] == "raw":
            return f"{value:0{field[3] * 2}x}"
        return str(value)

    def set(self, name, value):
        field = self._field(name)
        if name in READ_ONLY_FIELDS or field[0] in READ_ONLY_FIELDS:
            raise RecordError(f"{name} is read-only")
        kind = field[2]
        if kind == "raw":
            raise RecordError(f"{name} is a raw block; edit it with a hex editor")
        if kind == "ipv4" and isinstance(value, str) and "." in value:
            number = parse_dotted(value)
        elif isinstance(value, str):
            try:
                number = int(value, 0)
            except ValueError:
                raise RecordError(f"{name}: not an integer: {value!r}")
        else:
            number = int(value)
        lo, hi = field[4], field[5]
        if not lo <= number <= hi:
            raise RecordError(f"{name}: {number} out of range {lo}..{hi}")
        _put(self.payload, field[1], kind, field[3], number)

    @staticmethod
    def _field(name):
        try:
            return FIELD_BY_NAME[name]
        except KeyError:
            raise RecordError(f"unknown field {name!r} (try verify --fields)")

    def to_dict(self):
        out = {}
        for name, off, kind, size, lo, hi, default, group, label, note in FIELDS:
            value = _get(self.payload, off, kind, size)
            out[name] = {
                "offset": off,
                "file_offset": off + FILE_PAYLOAD_OFF,
                "group": group,
                "label": label,
                "value": value,
                "text": dotted(value) if kind == "ipv4" else value,
                "default": default,
                "min": lo,
                "max": hi,
                "read_only": name in READ_ONLY_FIELDS,
                "note": note,
            }
        return out


# ---------------------------------------------------------------------------
# validation / description
# ---------------------------------------------------------------------------

def verify_bytes(raw, where="<bytes>", strict_unknown=False):
    """Validate one 168-byte record. Returns a JSON-friendly report."""
    errors, warnings, info = [], [], []
    report = {"ok": False, "path": where, "errors": errors, "warnings": warnings,
              "info": info, "fields": {}}
    if len(raw) != SIZE:
        errors.append({"code": "size", "message": f"expected {SIZE} bytes, got {len(raw)}"})
        return report

    head = int.from_bytes(raw[0:2], "little")
    tail = int.from_bytes(raw[FILE_END:FILE_END + 2], "little")
    payload = raw[FILE_PAYLOAD_OFF:FILE_END]
    crc = crc16_arc(payload)
    report.update(crc=crc, size=len(raw), version=int.from_bytes(payload[0:4], "little"))
    if head != crc:
        errors.append({"code": "crc_header", "message": f"header CRC {head:#06x} != computed {crc:#06x}"})
    if tail != ((~crc) & 0xFFFF):
        errors.append({"code": "crc_tail", "message": f"tail {tail:#06x} is not ~{crc:#06x}"})

    version = report["version"]
    if version == VERSION:
        pass
    elif version in MIGRATABLE:
        errors.append({"code": "migratable",
                       "message": f"payload version {version:#x} is migratable to 0x10; "
                                  "Arcade GDX only writes 0x10"})
    else:
        errors.append({"code": "version",
                       "message": f"unsupported payload version {version:#x} (accept 0x10)"})

    values = {}
    for name, off, kind, size, lo, hi, default, group, label, note in FIELDS:
        value = _get(payload, off, kind, size)
        values[name] = value
        if name in READ_ONLY_FIELDS:
            if strict_unknown and name.startswith("unknown_") and value != 0:
                errors.append({"code": "unknown_nonzero", "field": name,
                               "message": f"strict mode: read-only field {name} is {value:#x}"})
            continue
        if kind == "raw":
            continue
        if not lo <= value <= hi:
            errors.append({"code": "range", "field": name,
                           "message": f"{name}={value} outside [{lo},{hi}]"})
    report["fields"] = values

    if version == VERSION and values.get("language"):
        warnings.append({"code": "language_boot_trap",
                         "field": "language",
                         "message": LANGUAGE_BOOT_TRAP.format(value=values["language"])})
    info.append({"code": "ic_vendor", "field": "ic_vendor", "message": IC_VENDOR_NOTE})
    if values.get("free_play") == 1:
        info.append({"code": "free_play", "message": "free_play=1: game/continue charges are stored but not charged"})
    if values.get("closing_mode") == 0:
        info.append({"code": "closing_disabled", "message": "closing_mode=0: daily/weekday closing values are ignored"})

    report["ok"] = not errors
    return report


def verify_file(path, **kwargs):
    with open(path, "rb") as handle:
        raw = handle.read()
    return verify_bytes(raw, path, **kwargs)


def describe(record):
    """Human-readable field lines, grouped like the operator menu."""
    lines = []
    group = None
    for name, off, kind, size, lo, hi, default, grp, label, note in FIELDS:
        if grp != group:
            lines.append(f"[{grp}]")
            group = grp
        value = record.text(name)
        mark = "" if _get(record.payload, off, kind, size) == default else f"  (default {default})"
        ro = "  read-only" if name in READ_ONLY_FIELDS else ""
        lines.append(f"  {name:<18} file {off + FILE_PAYLOAD_OFF:#04x}  {value:<10} {label}{mark}{ro}")
        if note:
            lines.append(f"  {'':<18}          {note}")
    return lines


# ---------------------------------------------------------------------------
# location (mirrors the guest: largest numeric suffix, FTestMode before GTestMode)
# ---------------------------------------------------------------------------

def default_dirs():
    """The TestMode directories under the launcher's F: and G: drives."""
    return [os.path.join(paths.SAVES_F, "TestMode"),
            os.path.join(paths.SAVES_G, "TestMode")]


def record_dirs(tree=None):
    """Directories to search, in the guest's order, for a tree or the launcher data."""
    if tree is None:
        return default_dirs()
    tree = os.path.abspath(os.path.expanduser(tree))
    if os.path.isfile(tree):
        return [os.path.dirname(tree)]
    out = []
    for rel in ("", "TestMode", "FTestMode", "GTestMode",
                os.path.join("F", "TestMode"), os.path.join("G", "TestMode")):
        directory = os.path.join(tree, rel) if rel else tree
        if directory not in out:
            out.append(directory)
    return out


def candidates(directory):
    """[(suffix, path, size, crc_ok)] for testmode_<digits>.bin, newest first."""
    found = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return found
    for entry in entries:
        match = NAME_RE.match(entry.name)
        if not match or not entry.is_file():
            continue
        path = entry.path
        try:
            size = entry.stat().st_size
        except OSError:
            continue
        ok = False
        if size == SIZE:
            try:
                with open(path, "rb") as handle:
                    raw = handle.read()
                if len(raw) == SIZE:
                    crc = crc16_arc(raw[FILE_PAYLOAD_OFF:FILE_END])
                    ok = (int.from_bytes(raw[0:2], "little") == crc
                          and int.from_bytes(raw[FILE_END:FILE_END + 2], "little")
                          == ((~crc) & 0xFFFF))
            except OSError:
                ok = False
        found.append(Candidate(int(match.group(1)), path, size, ok))
    found.sort(key=lambda item: (item.suffix, item.path), reverse=True)
    return found


def newest(directory):
    """The record the guest selects by name (largest suffix), or None."""
    rows = candidates(directory)
    return rows[0] if rows else None


def newest_valid(directory):
    """The largest-suffix record that is actually readable (size and CRC)."""
    for row in candidates(directory):
        if row.size == SIZE and row.crc_ok:
            return row
    return None


def locate(tree=None):
    """(directory, candidate) the guest reads first, or (None, None)."""
    for directory in record_dirs(tree):
        row = newest(directory)
        if row:
            return directory, row
    return None, None


# ---------------------------------------------------------------------------
# safe write / backup
# ---------------------------------------------------------------------------

def safe_write(record, path):
    """Atomic same-directory replace; the original is never truncated."""
    data = record.to_bytes()
    path = os.path.abspath(path)
    directory = os.path.dirname(path)
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix=".testmode-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _default_backup_dir(path):
    """A sibling of the TestMode folder: outside the guest's testmode_* glob."""
    return os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), "..", "TestMode-backup"))


def backup(path, backup_dir=None):
    """Copy PATH byte-for-byte to a timestamped .bak outside the guest glob; return its path."""
    path = os.path.abspath(path)
    if backup_dir is None:
        backup_dir = _default_backup_dir(path)
    backup_dir = os.path.abspath(backup_dir)
    record_dir = os.path.dirname(path)
    if backup_dir == record_dir:
        raise RecordError(
            "backup directory must stay outside the guest's testmode_* glob; "
            f"{backup_dir} is the record directory")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base = os.path.join(backup_dir, f"{os.path.basename(path)}.{stamp}")
    target = base + ".bak"
    counter = 1
    while os.path.exists(target):
        target = f"{base}.{counter}.bak"
        counter += 1
    with open(path, "rb") as source:
        raw = source.read()
    with open(target, "xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    with open(target, "rb") as check:
        copied = check.read()
    if hashlib.sha256(copied).digest() != hashlib.sha256(raw).digest():
        raise RecordError(f"backup {target} does not match {path}")
    return target


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------

def edit(path, edits, write=False, new=False, backup_dir=None,
         allow_shadowed=False, force_language=False):
    """Apply NAME=VALUE edits to the record at PATH (or resolve a directory).

    Returns a dict: record, target, changed, written, backup, report.
    """
    path = os.path.abspath(path)
    write = write or new          # --new only means something as a write
    report = verify_file(path)
    record = Record.from_file(path)
    for item in edits:
        if "=" not in item:
            raise RecordError(f"--set needs NAME=VALUE, got {item!r}")
        name, value = item.split("=", 1)
        record.set(name.strip(), value.strip())

    directory = os.path.dirname(path)
    if new:
        rows = candidates(directory)
        target = os.path.join(directory, f"testmode_{(rows[0].suffix + 1) if rows else int(time.time())}.bin")
    else:
        target = path
        first = newest(directory)
        if first and os.path.abspath(first.path) != path and not allow_shadowed:
            raise RecordError(
                f"{first.path} has a higher suffix and is the file the guest reads; "
                "edit it, or use --new, or pass --allow-shadowed")

    if record.get("language") != 0 and write and not force_language:
        raise RecordError(LANGUAGE_BOOT_TRAP.format(value=record.get("language"))
                          + " Pass --force-language to write it anyway.")

    data = record.to_bytes()
    changed = []
    if not new:
        with open(path, "rb") as handle:
            old = handle.read()
        changed = [i for i in range(SIZE) if old[i] != data[i]]
    result = {"record": record, "target": target, "changed": changed,
              "written": False, "backup": None, "report": report}
    if not write:
        return result

    if report["errors"]:
        raise RecordError("refusing to edit a record that does not verify: "
                          + "; ".join(e["message"] for e in report["errors"]))
    result["backup"] = backup(path, backup_dir)
    safe_write(record, target)
    check = Record.from_file(target)
    if bytes(check.payload) != bytes(record.payload):
        raise RecordError(f"reload of {target} does not match what was written")
    result["written"] = True
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _resolve(path):
    """A record file from PATH (file, tree or directory), or the guest's default record."""
    if path:
        path = os.path.abspath(os.path.expanduser(path))
        if os.path.isfile(path):
            return path
        _, row = locate(path)
        return row.path if row else None
    _, row = locate(None)
    return row.path if row else None


def _rows(directory):
    return candidates(directory)


def _cmd_list(args):
    dirs = default_dirs() if not args.path else record_dirs(args.path)
    selected = None
    output = []
    for directory in dirs:
        rows = _rows(directory)
        entry = {"directory": directory, "candidates": []}
        for row in rows:
            is_selected = selected is None and row is rows[0]
            if is_selected:
                selected = row.path
            entry["candidates"].append({
                "suffix": row.suffix, "path": row.path, "size": row.size,
                "crc_ok": row.crc_ok, "selected": is_selected})
        output.append(entry)
        if rows and not args.all:
            break
    if args.json:
        print(json.dumps(output, indent=2))
        return 0 if selected else 1
    any_row = False
    for entry in output:
        print(entry["directory"])
        if not entry["candidates"]:
            print("  (no testmode_<time64>.bin)")
            continue
        any_row = True
        for row in entry["candidates"]:
            flags = ("selected" if row["selected"] else "        ")
            crc = "crc-ok" if row["crc_ok"] else ("BAD-CRC" if row["size"] == SIZE else "BAD-SIZE")
            print(f"  {row['suffix']:<12} {row['size']:<6} {crc:<8} {flags} {row['path']}")
    return 0 if any_row else 1


def _cmd_verify(args):
    path = _resolve(args.path)
    if not path:
        print("error: no testmode_<time64>.bin found", file=sys.stderr)
        return 1
    report = verify_file(path, strict_unknown=args.strict_unknown)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{path}: {'OK' if report['ok'] else 'FAIL'}  version {report.get('version', 0):#x}  CRC {report.get('crc', 0):#06x}")
        for item in report["errors"]:
            print(f"  error: {item['message']}")
        for item in report["warnings"]:
            print(f"  warn:  {item['message']}")
        for item in report["info"]:
            print(f"  note:  {item['message']}")
        if args.fields and report["ok"]:
            record = Record.from_file(path)
            for line in describe(record):
                print(line)
    return 0 if report["ok"] else 1


def _cmd_backup(args):
    path = _resolve(args.path)
    if not path:
        print("error: no testmode_<time64>.bin found", file=sys.stderr)
        return 1
    target = backup(path, args.out)
    print(f"backed up {path} -> {target}")
    return 0


def _cmd_edit(args):
    path = _resolve(args.path)
    if not path:
        print("error: no testmode_<time64>.bin found", file=sys.stderr)
        return 1
    result = edit(path, args.set, write=args.write, new=args.new,
                  backup_dir=args.backup_dir, allow_shadowed=args.allow_shadowed,
                  force_language=args.force_language)
    record = result["record"]
    if result["written"]:
        print(f"wrote {result['target']}  CRC {crc16_arc(bytes(record.payload)):#06x}")
        if result["backup"]:
            print(f"backup: {result['backup']}")
    else:
        print(f"dry run: {len(result['changed'])} byte(s) would change at "
              + (", ".join(f"{i:#04x}" for i in result["changed"][:16]) or "-"))
        print(f"CRC would be {crc16_arc(bytes(record.payload)):#06x} (pass --write to save)")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agdx testmode",
                                     description="Test Mode operator record (testmode_<time64>.bin).")
    sub = parser.add_subparsers(dest="cmd")

    p_list = sub.add_parser("list", help="show testmode_*.bin in the guest's selection order")
    p_list.add_argument("path", nargs="?", help="record file, TestMode directory or game tree")
    p_list.add_argument("--json", action="store_true")
    p_list.add_argument("--all", action="store_true", help="every directory, not only until the first non-empty")

    p_verify = sub.add_parser("verify", help="check size, version, CRC and ranges; describe the record")
    p_verify.add_argument("path", nargs="?", help="record file, TestMode directory or game tree")
    p_verify.add_argument("--json", action="store_true")
    p_verify.add_argument("--fields", action="store_true", help="print every field of a valid record")
    p_verify.add_argument("--strict-unknown", action="store_true", help="treat nonzero unknown fields as errors")

    p_backup = sub.add_parser("backup", help="copy the selected record outside the guest's testmode_* glob")
    p_backup.add_argument("path", nargs="?", help="record file, TestMode directory or game tree")
    p_backup.add_argument("--out", help="backup directory (default: a TestMode-backup sibling)")

    p_edit = sub.add_parser("edit", help="set validated fields (dry run unless --write/--new)")
    p_edit.add_argument("path", nargs="?", help="record file, TestMode directory or game tree")
    p_edit.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    mode = p_edit.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="back up, then overwrite PATH atomically")
    mode.add_argument("--new", action="store_true", help="write testmode_<max+1>.bin instead")
    p_edit.add_argument("--backup-dir", help="backup directory (default: a TestMode-backup sibling)")
    p_edit.add_argument("--allow-shadowed", action="store_true",
                        help="edit a record that a higher-suffix file shadows")
    p_edit.add_argument("--force-language", action="store_true",
                        help="write language != 0 even though only 0 boots")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            return _cmd_list(args)
        if args.cmd == "verify":
            return _cmd_verify(args)
        if args.cmd == "backup":
            return _cmd_backup(args)
        if args.cmd == "edit":
            return _cmd_edit(args)
        parser.print_help()
        return 2
    except RecordError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
