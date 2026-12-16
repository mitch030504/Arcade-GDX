#!/usr/bin/env python3
"""Analog calibration shared by the loader INI and the Test Mode record.

The guest's Test Mode ``I/O test -> Analog`` page captures the live JVS
values and stores six 16-bit fields in the operator record at ``+0x28..+0x3C``:
steering centre/full end, accelerator rest/full press and brake rest/full
press.  The loader publishes the JVS analog values through the same spans;
its ``[Analog]`` INI keys mirror the record fields so an operator calibration
can be inspected or applied without editing the guest's file.

``run.py analog show|set|from-record|clear`` is the command line and the
settings window edits the same keys.  ``from-record`` imports what the
in-game Analog page saved; F10 in game learns the span from the wheel's
observed travel and writes the INI directly (``hook/src/input.c``).

The module is stdlib-only and Qt-free so the host tests can import it.
"""

from __future__ import annotations

import argparse
import os
import sys

from . import paths

SECTION = "Analog"

# (record field, INI key, cabinet default, description)
FIELDS = (
    ("wheel_center", "WheelCenter", 0x7FFF, "steering centre"),
    ("wheel_max", "WheelMax", 0xF000, "steering full end"),
    ("accel_center", "AccelCenter", 0xA000, "accelerator rest"),
    ("accel_max", "AccelMax", 0xD000, "accelerator full press"),
    ("brake_center", "BrakeCenter", 0xA000, "brake rest"),
    ("brake_max", "BrakeMax", 0xD000, "brake full press"),
)

BY_RECORD = {field[0]: field for field in FIELDS}
BY_INI = {field[1].lower(): field for field in FIELDS}


def factory():
    """The six cabinet-record defaults, keyed by INI name."""
    return {field[1]: field[2] for field in FIELDS}


def field(name):
    """(record, INI, default, label) for a record field or INI key name."""
    key = str(name).strip().lower()
    for row in FIELDS:
        if key in (row[0].lower(), row[1].lower()):
            return row
    raise ValueError(
        f"unknown analog field {name!r}: use " + ", ".join(row[0] for row in FIELDS))


def parse_value(text):
    """0..0xFFFF from decimal or 0x-prefixed text; ValueError otherwise."""
    text = str(text).strip()
    if not text:
        raise ValueError("empty value")
    try:
        value = int(text, 0)
    except ValueError:
        raise ValueError(f"not a number: {text!r}") from None
    if not 0 <= value <= 0xFFFF:
        raise ValueError(f"{value} outside 0..0xFFFF")
    return value


def read_ini(path):
    """The six values set in PATH's [Analog] section (absent/invalid omitted)."""
    out = {}
    if not path or not os.path.exists(path):
        return out
    section = None
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            text = line.strip()
            if text.startswith("[") and text.endswith("]"):
                section = text[1:-1].strip()
                continue
            if section != SECTION or not text or text[0] in ";#" or "=" not in text:
                continue
            key, value = text.split("=", 1)
            row = BY_INI.get(key.strip().lower())
            if row is None:
                continue
            try:
                out[row[1]] = parse_value(value.split(";", 1)[0])
            except ValueError:
                pass
    return out


def write_ini(path, values):
    """Set the given [Analog] keys in PATH, preserving every other line.

    ``None`` removes a key (back to the factory default).  The write is
    atomic (temp file + os.replace in the same directory).
    """
    wanted = {key: value for key, value in values.items() if key in factory()}
    if not wanted:
        return
    set_values = {key: value for key, value in wanted.items() if value is not None}
    removed = {key for key, value in wanted.items() if value is None}

    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace", newline="") as handle:
            lines = handle.readlines()
    else:
        lines = []

    out = []
    section = None
    done = set()
    section_seen = False

    def flush():
        if not out:
            return
        if not out[-1].endswith(("\n", "\r")):
            out[-1] += "\n"
        for key in wanted:
            if key not in done and key in set_values:
                out.append(f"{key} = {set_values[key]}\n")

    for line in lines:
        text = line.strip()
        if text.startswith("[") and text.endswith("]"):
            if section == SECTION:
                flush()
            section = text[1:-1].strip()
            if section == SECTION:
                section_seen = True
            out.append(line)
            continue
        if section == SECTION and text and text[0] not in ";#" and "=" in text:
            key_text = text.split("=", 1)[0].strip()
            hit = next((key for key in wanted if key.lower() == key_text.lower()), None)
            if hit is not None:
                done.add(hit)
                if hit in removed:
                    continue
                body, sep, comment = line.rstrip("\r\n").partition(";")
                indent = body[:len(body) - len(body.lstrip())]
                newline = f"{indent}{key_text} = {set_values[hit]}"
                if sep:
                    newline += " ;" + comment
                out.append(newline + line[len(line.rstrip("\r\n")):])
                continue
        out.append(line)

    if section == SECTION:
        flush()
    if not section_seen:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] += "\n"
        if out:
            out.append("\n")
        out.append(f"[{SECTION}]\n")
        for key in wanted:
            if key in set_values:
                out.append(f"{key} = {set_values[key]}\n")

    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        handle.writelines(out)
    os.replace(tmp, path)


def from_record(record):
    """The six INI values carried by a testmode.Record."""
    return {row[1]: record.get(row[0]) for row in FIELDS}


def newest_record(tree=None):
    """(path, Record) of the operator record the guest would read, or (None, None)."""
    from . import testmode

    directory, row = testmode.locate(tree)
    if row is None:
        return None, None
    with open(row.path, "rb") as handle:
        return row.path, testmode.Record.from_bytes(handle.read())


def _fmt(value):
    return f"{value} (0x{value:04X})"


def _cmd_show(args):
    ini = read_ini(args.ini)
    path, record = (None, None)
    try:
        path, record = newest_record(args.record)
    except (OSError, ValueError):
        pass
    record_values = from_record(record) if record else {}
    print(f"[{SECTION}] {args.ini}")
    for _rec, key, default, label in FIELDS:
        value = ini.get(key)
        row = f"  {key:<11} " + (_fmt(value) if value is not None
                                else f"not set (factory {_fmt(default)})")
        row += f"  {label}"
        if key in record_values:
            row += f"  record {_fmt(record_values[key])}"
            if value is not None and value != record_values[key]:
                row += "  (differs)"
        print(row)
    if path:
        print(f"record: {path}")
    return 0


def _write(changes, path, write):
    if not write:
        for key, value in changes.items():
            print(f"would {'remove' if value is None else 'set'} {key}"
                  + ("" if value is None else f" = {value} (0x{value:04X})"))
        print("pass --write to save")
        return 0
    write_ini(path, changes)
    print(f"wrote {path}")
    return 0


def _cmd_set(args):
    changes = {}
    for item in args.assignments:
        if "=" not in item:
            raise ValueError(f"expected NAME=VALUE, got {item!r}")
        name, value = item.split("=", 1)
        changes[field(name)[1]] = parse_value(value)
    return _write(changes, args.ini, args.write)


def _cmd_from_record(args):
    if args.record:
        path = args.record
        from . import testmode
        directory, row = testmode.locate(path)
        if row is None:
            raise ValueError(f"no testmode_<time64>.bin under {path}")
        path = row.path
        with open(path, "rb") as handle:
            record = testmode.Record.from_bytes(handle.read())
    else:
        path, record = newest_record()
        if record is None:
            raise ValueError("no testmode_<time64>.bin found")
    changes = from_record(record)
    print(f"record: {path}")
    return _write(changes, args.ini, args.write)


def _cmd_clear(args):
    return _write({key: None for key in factory()}, args.ini, args.write)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="agdx analog",
        description="JVS analog calibration values ([Analog] in mkdxhook.ini).")
    sub = parser.add_subparsers(dest="cmd")

    p_show = sub.add_parser("show", help="INI, factory and Test Mode record values")
    p_show.add_argument("--ini", default=paths.INI)
    p_show.add_argument("--record", help="record file, TestMode directory or game tree")

    p_set = sub.add_parser("set", help="set values (dry run unless --write)")
    p_set.add_argument("assignments", nargs="+", metavar="NAME=VALUE")
    p_set.add_argument("--ini", default=paths.INI)
    p_set.add_argument("--write", action="store_true")

    p_record = sub.add_parser("from-record",
                              help="import the in-game Analog page values (dry run unless --write)")
    p_record.add_argument("record", nargs="?", help="record file, TestMode directory or game tree")
    p_record.add_argument("--ini", default=paths.INI)
    p_record.add_argument("--write", action="store_true")

    p_clear = sub.add_parser("clear", help="remove the keys (back to the cabinet defaults)")
    p_clear.add_argument("--ini", default=paths.INI)
    p_clear.add_argument("--write", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "show":
            return _cmd_show(args)
        if args.cmd == "set":
            return _cmd_set(args)
        if args.cmd == "from-record":
            return _cmd_from_record(args)
        if args.cmd == "clear":
            return _cmd_clear(args)
        parser.print_help()
        return 2
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
