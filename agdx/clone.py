#!/usr/bin/env python3
"""Clone battles for Arcade GDX (fork parity gap E7, main-project E8).

This ports the main project's independent clone plane
(``services/mkdx_auth/clone.py`` + ``guest_avatar.py``,
``tools/world/clone.py``, ``tools/re/clone_guest.py``; see the main
project's ``docs/plans/clone-battle.md``) to the fork's local-file model:

* **Record**: our own ``mkdx-clone/1`` JSON record (identity, three item
  slots, four driving-style values, bounded trace).  One active clone per
  owner.  In the fork the owner is a Banapass card (``access_code``), not a
  ``mkdx_auth`` account; the record carries it as both ``owner_id`` and
  ``account_id`` (alias) so records export/import across the two planes.
* **Storage**: one JSON file per owner under ``paths.CLONES``
  (``recompdata/clones/``).  No database and no network service is added.
* **Guest flow**: ``agdx/server.py`` answers the guest's own
  ``/avatar/getData`` (decoded from ``0x705870``: ``reply[1]`` is an array
  of 24-element clones) from this store when ``[Options] CloneBattles = 1``.
  That mapping, the 0xA8 source record and the 0x9C runtime conversion are
  the *proven* pieces ported from the main project.  The dedicated clone
  challenge race (``sel=34``) and its result/exp screens were **not**
  driven in the fork; there is no live claim beyond the guest's own parser
  consuming the reply.  See ``docs/clone-battle.md``.

Not TeknoParrot's clone schema/service, not an All.Net packet and not a
captured retail ``/avatar/getData`` body.  The optional 0xA8 fields
element 10 / runtime ``+0x58`` and element 23 / ``0xA8+0x38`` are
structurally decoded but semantically unnamed; the fork keeps the guest
constructor defaults (``-1`` / ``"0"``) exactly like the main project.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import re
import secrets
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from . import paths

CLONE_SCHEMA = "mkdx-clone/1"
MAX_INPUTS = 20_000
MAX_LINES = 2_000
MAX_ITEMS = 64
MAX_LAPS = 16
MAX_COURSE = 64
OUTCOMES = ("clone_win", "challenger_win", "draw")
# 0x7602F0 materialises at most three 0x9C runtime records.
MAX_GUEST_CLONES = 3
RANK_LADDER = ("rookie", "bronze", "silver", "gold", "platinum", "legend")

# --- guest /avatar/getData element (port of services/mkdx_auth/guest_avatar.py)
ELEMENT_LEN = 24
SOURCE_SIZE = 0xA8
RUNTIME_SIZE = 0x9C
STYLE_SCALE = 0.001

ELEMENT_FIELDS: tuple[tuple[int, str, str, int], ...] = (
    (0, "place_id", "str", 0x00),
    (1, "prefecture_id", "int", 0x40),
    (2, "name", "str", 0x1C),
    (3, "honor_id", "int", 0x48),
    (4, "honor_type_id", "int", 0x44),
    (5, "chara", "int", 0x4C),
    (6, "chara_type", "int", 0x50),
    (7, "kart", "int", 0x54),
    (8, "kart_color", "int", 0x58),
    (9, "avatar_id", "int", 0x60),
    (10, "field_10", "int", 0x5C),
    (11, "item_id_1", "int", 0x64),
    (12, "item_lv_1", "int", 0x70),
    (13, "item_id_2", "int", 0x68),
    (14, "item_lv_2", "int", 0x74),
    (15, "item_id_3", "int", 0x6C),
    (16, "item_lv_3", "int", 0x78),
    (17, "rank", "int", 0x7C),
    (18, "speed_rate", "int", 0x80),
    (19, "drift_rate", "int", 0x84),
    (20, "start_dash", "int", 0x88),
    (21, "intelligence", "int", 0x8C),
    (22, "friend_flag", "int", 0x90),
    (23, "flags_hex", "hex", 0x38),
)

RUNTIME_MAP: tuple[tuple[int, str, Optional[str], str], ...] = (
    (0x00, "name", "name", "char[0x20]"),
    (0x20, "place_id", "place_id", "char[0x10]"),
    (0x30, "reserved_30", None, "zero"),
    (0x34, "reserved_34", None, "zero"),
    (0x38, "reserved_38", None, "zero"),
    (0x3C, "reserved_3c", None, "zero byte"),
    (0x40, "prefecture_id", "prefecture_id", "int"),
    (0x44, "friend_flag", "friend_flag", "int"),
    (0x48, "rank", "rank", "int"),
    (0x4C, "honor_type_id", "honor_type_id", "int"),
    (0x50, "honor_id", "honor_id", "int"),
    (0x54, "avatar_id", "avatar_id", "int"),
    (0x58, "field_58", "field_10", "int, default -1"),
    (0x5C, "namcam_frame", None, "int, constructor 0; wire has no field"),
    (0x60, "chara", "chara", "int, constructor 22"),
    (0x64, "chara_type", "chara_type", "int"),
    (0x68, "kart", "kart", "int"),
    (0x6C, "kart_color", "kart_color", "int"),
    (0x70, "item_id_1", "item_id_1", "int, constructor -1"),
    (0x74, "item_id_2", "item_id_2", "int, constructor -1"),
    (0x78, "item_id_3", "item_id_3", "int, constructor -1"),
    (0x7C, "item_lv_1", None, "int, constructor 1; wire level not copied"),
    (0x80, "item_lv_2", None, "int, constructor 1; wire level not copied"),
    (0x84, "item_lv_3", None, "int, constructor 1; wire level not copied"),
    (0x88, "speed_rate", "speed_rate", "f32 = int * 0.001"),
    (0x8C, "drift_rate", "drift_rate", "f32 = int * 0.001"),
    (0x90, "start_dash", "start_dash", "f32 = int * 0.001"),
    (0x94, "intelligence", "intelligence", "int"),
    (0x98, "reserved_98", None, "int, constructor -1"),
)

INT_LIMITS = {
    "prefecture_id": (-1, 0x7FFFFFFF),
    "honor_id": (-1, 0x7FFFFFFF),
    "honor_type_id": (-1, 0x7FFFFFFF),
    "chara": (0, 0x7FFFFFFF),
    "chara_type": (0, 0x7FFFFFFF),
    "kart": (0, 0x7FFFFFFF),
    "kart_color": (0, 0x7FFFFFFF),
    "avatar_id": (-1, 0x7FFFFFFF),
    "field_10": (-1, 0x7FFFFFFF),
    "item_id_1": (-1, 0x7FFFFFFF),
    "item_id_2": (-1, 0x7FFFFFFF),
    "item_id_3": (-1, 0x7FFFFFFF),
    "item_lv_1": (1, 100),
    "item_lv_2": (1, 100),
    "item_lv_3": (1, 100),
    "rank": (0, 0x7FFFFFFF),
    "speed_rate": (0, 10_000),
    "drift_rate": (0, 10_000),
    "start_dash": (0, 10_000),
    "intelligence": (0, 100),
    "friend_flag": (0, 1),
}

NAME_LIMIT = 31
PLACE_LIMIT = 15


class CloneError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class AvatarCloneError(ValueError):
    """A ``mkdx-clone/1`` record that cannot be represented in the guest."""


def _canonical(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CloneError(422, "invalid_" + name, name + " must be an integer")
    if not low <= value <= high:
        raise CloneError(422, "invalid_" + name,
                         "%s must be %d..%d" % (name, low, high))
    return value


def _as_float(value: Any, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CloneError(422, "invalid_" + name, name + " must be a number")
    number = float(value)
    if not low <= number <= high:
        raise CloneError(422, "invalid_" + name,
                         "%s must be %.3f..%.3f" % (name, low, high))
    return round(number, 6)


def _as_text(value: Any, name: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CloneError(422, "invalid_" + name, name + " must be a string")
    return value.strip()[:limit]


def _time_sorted(rows: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    previous = -1
    for row in rows:
        stamp = row["t_ms"]
        if stamp < previous:
            raise CloneError(422, "invalid_" + name,
                             name + " must be ordered by t_ms")
        previous = stamp
    return rows


# ---------------------------------------------------------------------------
# configuration ([Options] CloneBattles / [Clone] in mkdxhook.ini)
# ---------------------------------------------------------------------------

@dataclass
class CloneConfig:
    enabled: bool = False            # [Options] CloneBattles (default off)
    clones_dir: str = ""             # [Clone] Dir / AGDX_CLONE_DIR / paths.CLONES
    max_guest_clones: int = MAX_GUEST_CLONES
    ini_path: str = ""


def _cfg_bool(value: Any, default: bool = False) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return default


def read_clone_config(ini_path: Optional[str] = None) -> CloneConfig:
    path = ini_path or paths.INI
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        try:
            cp.read(path, encoding="latin-1")
        except (OSError, configparser.Error):
            pass
    enabled = _cfg_bool(cp.get("Options", "CloneBattles", fallback=""), False)
    if not cp.get("Options", "CloneBattles", fallback="").strip():
        enabled = _cfg_bool(cp.get("Clone", "Enabled", fallback="0"), False)
    raw_max = str(cp.get("Clone", "MaxGuestClones", fallback="3")).strip()
    try:
        max_guest = int(raw_max)
    except ValueError as exc:
        raise CloneError(422, "invalid_max_guest_clones",
                         "[Clone] MaxGuestClones must be an integer: %s" % raw_max) from exc
    if not 1 <= max_guest <= MAX_GUEST_CLONES:
        raise CloneError(422, "invalid_max_guest_clones",
                         "[Clone] MaxGuestClones must be 1..%d" % MAX_GUEST_CLONES)
    clones_dir = (os.environ.get("AGDX_CLONE_DIR")
                  or os.environ.get("MKDX_CLONE_DIR")
                  or str(cp.get("Clone", "Dir", fallback="")).strip()
                  or paths.CLONES)
    clones_dir = os.path.abspath(os.path.expanduser(clones_dir))
    return CloneConfig(enabled=enabled, clones_dir=clones_dir,
                       max_guest_clones=max_guest, ini_path=path)


def default_resolved(name: str = "PLAYER") -> dict[str, Any]:
    return {
        "name": name or "PLAYER",
        "rank_id": "rookie",
        "rank_name": "Rookie",
        "plate_id": "plate-rookie",
        "plate_label": "RANK PLATE - ROOKIE",
    }


# ---------------------------------------------------------------------------
# Banapass-card identity helpers (the fork's owner registry)
# ---------------------------------------------------------------------------

def load_card_by_access(access_code: str, cards_dir: Optional[str] = None) -> Optional[dict[str, Any]]:
    directory = cards_dir or paths.CARDS
    if not access_code or not os.path.isdir(directory):
        return None
    direct = os.path.join(directory, "%s.json" % access_code)
    candidates: list[str] = []
    if os.path.isfile(direct):
        candidates.append(direct)
    else:
        candidates = [os.path.join(directory, n) for n in sorted(os.listdir(directory))
                      if n.endswith(".json")]
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as fh:
                card = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(card, dict) and str(card.get("access_code", "")) == str(access_code):
            return card
    return None


def card_owner(card: Mapping[str, Any]) -> str:
    access = str(card.get("access_code", "") or "").strip()
    if access:
        return access
    amid = card.get("amid")
    if amid not in (None, ""):
        return "amid-%s" % amid
    return ""


def resolved_identity_for_card(card: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    resolved = default_resolved()
    if not card:
        return resolved
    name = str(card.get("player_name") or card.get("name") or "").strip()
    if name:
        resolved["name"] = name
    for key in ("rank_id", "rank_name", "plate_id", "plate_label"):
        value = card.get(key)
        if isinstance(value, str) and value.strip():
            resolved[key] = value.strip()
    return resolved


def active_card_owner(ini_path: Optional[str] = None) -> str:
    path = ini_path or paths.INI
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return ""
    return str(cp.get("Card", "AccessCode", fallback="")).strip()


# ---------------------------------------------------------------------------
# validation (ported from services/mkdx_auth/clone.py CloneService.normalize_*)
# ---------------------------------------------------------------------------

def normalize_style(payload: Any) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    return {
        "speed_rate": _as_float(data.get("speed_rate", 1.0), "speed_rate", 0.0, 2.0),
        "drift_rate": _as_float(data.get("drift_rate", 1.0), "drift_rate", 0.0, 2.0),
        "start_dash": _as_float(data.get("start_dash", 0.0), "start_dash", 0.0, 1.0),
        "intelligence": _as_int(data.get("intelligence", 0), "intelligence", 0, 100),
    }


def normalize_loadout(payload: Any) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    raw = data.get("items")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise CloneError(422, "invalid_items", "items must be a list")
    if len(raw) > 3:
        raise CloneError(422, "invalid_items",
                         "items must contain at most three slots")
    items: list[dict[str, int]] = []
    for entry in raw:
        row = entry if isinstance(entry, dict) else {}
        items.append({
            "id": _as_int(row.get("id", 0), "item_id", 0, 999),
            "level": _as_int(row.get("level", 0), "item_level", 0, 99),
        })
    while len(items) < 3:
        items.append({"id": 0, "level": 0})
    return {"items": items}


def normalize_trace(payload: Any) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    course = _as_text(data.get("course_id", ""), "course_id", MAX_COURSE)
    mode = _as_int(data.get("mode", 0), "mode", 0, 8)

    raw_inputs = data.get("inputs", [])
    if not isinstance(raw_inputs, list) or len(raw_inputs) > MAX_INPUTS:
        raise CloneError(422, "invalid_inputs",
                         "inputs must be a list of at most %d" % MAX_INPUTS)
    inputs: list[dict[str, int]] = []
    for entry in raw_inputs:
        row = entry if isinstance(entry, dict) else {}
        inputs.append({
            "t_ms": _as_int(row.get("t_ms", 0), "input_t", 0, 3_600_000),
            "throttle": _as_int(row.get("throttle", 0), "throttle", 0, 255),
            "brake": _as_int(row.get("brake", 0), "brake", 0, 255),
            "steer": _as_int(row.get("steer", 0), "steer", -32768, 32767),
            "buttons": _as_int(row.get("buttons", 0), "buttons", 0, 0xFFFF),
        })
    inputs = _time_sorted(inputs, "inputs")

    raw_lines = data.get("lines", [])
    if not isinstance(raw_lines, list) or len(raw_lines) > MAX_LINES:
        raise CloneError(422, "invalid_lines",
                         "lines must be a list of at most %d" % MAX_LINES)
    lines: list[dict[str, Any]] = []
    for entry in raw_lines:
        row = entry if isinstance(entry, dict) else {}
        lines.append({
            "t_ms": _as_int(row.get("t_ms", 0), "line_t", 0, 3_600_000),
            "x": _as_float(row.get("x", 0.0), "x", -1_000_000, 1_000_000),
            "y": _as_float(row.get("y", 0.0), "y", -1_000_000, 1_000_000),
            "z": _as_float(row.get("z", 0.0), "z", -1_000_000, 1_000_000),
            "speed": _as_float(row.get("speed", 0.0), "speed", 0.0, 1_000.0),
        })
    lines = _time_sorted(lines, "lines")

    raw_laps = data.get("lap_times_ms", [])
    if not isinstance(raw_laps, list) or len(raw_laps) > MAX_LAPS:
        raise CloneError(422, "invalid_lap_times",
                         "lap_times_ms must be a list of at most %d" % MAX_LAPS)
    lap_times = [_as_int(value, "lap_time", 1_000, 3_600_000) for value in raw_laps]

    raw_items = data.get("items_used", [])
    if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS:
        raise CloneError(422, "invalid_items_used",
                         "items_used must be a list of at most %d" % MAX_ITEMS)
    items_used: list[dict[str, int]] = []
    for entry in raw_items:
        row = entry if isinstance(entry, dict) else {}
        items_used.append({
            "t_ms": _as_int(row.get("t_ms", 0), "item_t", 0, 3_600_000),
            "item_id": _as_int(row.get("item_id", 0), "item_id", 0, 999),
        })
    items_used = _time_sorted(items_used, "items_used")

    if not (inputs or lines or lap_times or items_used):
        raise CloneError(422, "empty_trace",
                         "trace needs inputs, lines, lap_times_ms or items_used")
    return {
        "course_id": course,
        "mode": mode,
        "inputs": inputs,
        "lines": lines,
        "lap_times_ms": lap_times,
        "items_used": items_used,
    }


def normalize_identity(payload: Any, resolved: Mapping[str, Any]) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    base = resolved if isinstance(resolved, Mapping) else {}
    def pick(key: str, fallback: str) -> str:
        return _as_text(data.get(key, fallback), key, 64) or fallback
    out: dict[str, Any] = {
        "name": _as_text(data.get("name", base.get("name", "PLAYER")),
                         "name", 32) or str(base.get("name", "PLAYER")),
        "rank_id": pick("rank_id", str(base.get("rank_id", "rookie")))[:32],
        "rank_name": pick("rank_name", str(base.get("rank_name", "Rookie")))[:32],
        "plate_id": pick("plate_id", str(base.get("plate_id", "plate-rookie"))),
        "plate_label": pick("plate_label",
                            str(base.get("plate_label", "RANK PLATE - ROOKIE"))),
        "chara": _as_int(data.get("chara", 0), "chara", 0, 255),
        "chara_type": _as_int(data.get("chara_type", 0), "chara_type", 0, 255),
        "kart": _as_int(data.get("kart", 0), "kart", 0, 255),
        "kart_color": _as_int(data.get("kart_color", 0), "kart_color", 0, 255),
        "avatar_id": _as_int(data.get("avatar_id", 0), "avatar_id", 0, 255),
        "namcam_frame": _as_int(data.get("namcam_frame", 0), "namcam_frame", 0, 255),
        "place_id": _as_text(data.get("place_id", ""), "place_id", 32),
        "prefecture_id": _as_int(data.get("prefecture_id", 0),
                                  "prefecture_id", 0, 255),
        "honor_type_id": _as_int(data.get("honor_type_id", 0),
                                 "honor_type_id", 0, 255),
        "honor_id": _as_int(data.get("honor_id", 0), "honor_id", 0, 255),
    }
    if "rank_index" in data:
        out["rank_index"] = _as_int(data["rank_index"], "rank_index", 0, 5)
    elif "rank_name" not in data:
        # A payload that names only rank_id (e.g. CLI --identity) should not
        # keep the archive default's mismatched rank_name.
        rid = str(out["rank_id"]).lower()
        for ladder_name in RANK_LADDER:
            if ladder_name in rid:
                out["rank_name"] = ladder_name.capitalize()
                break
    return out


# ---------------------------------------------------------------------------
# guest element mapping (ported from guest_avatar.py / clone_guest.py)
# ---------------------------------------------------------------------------

def _guest_int(slot: Any, name: str) -> int:
    if isinstance(slot, bool) or not isinstance(slot, int):
        raise AvatarCloneError(f"{name} must be an integer")
    low, high = INT_LIMITS[name]
    return max(low, min(high, slot))


def _guest_text(slot: Any, name: str, limit: int) -> str:
    if not isinstance(slot, str):
        raise AvatarCloneError(f"{name} must be a string")
    try:
        slot.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AvatarCloneError(f"{name} is not UTF-8 encodable") from exc
    return slot[:limit]


def _guest_hex(slot: Any, name: str) -> str:
    if isinstance(slot, int) and not isinstance(slot, bool):
        if slot < 0:
            raise AvatarCloneError(f"{name} must not be negative")
        return f"{slot:08X}"
    if not isinstance(slot, str):
        raise AvatarCloneError(f"{name} must be a hex string")
    text = slot.strip()
    if not text:
        return "0"
    try:
        int(text, 16)
    except ValueError as exc:
        raise AvatarCloneError(f"{name} is not hexadecimal") from exc
    return text


def decode_element(element: Iterable[Any]) -> dict[str, Any]:
    """Decode one 24-element guest clone element (the 0xA8 source record)."""
    values = list(element)
    if len(values) != ELEMENT_LEN:
        raise AvatarCloneError(
            f"clone element has {len(values)} fields, expected {ELEMENT_LEN}")
    out: dict[str, Any] = {}
    for idx, name, kind, offset in ELEMENT_FIELDS:
        value = values[idx]
        if kind == "str":
            if not isinstance(value, str):
                raise AvatarCloneError(f"element[{idx}] ({name}) must be a string")
            out[name] = value
        elif kind == "hex":
            out[name] = _guest_hex(value, name)
        else:
            out[name] = _guest_int(value, name)
        out[f"{name}@0x{offset:02X}"] = out[name]
    return out


def decode_reply(reply: Any) -> dict[str, Any]:
    """Decode an ``/avatar/getData`` reply into ``{result, clones}``."""
    if not isinstance(reply, list) or len(reply) < 2:
        raise AvatarCloneError("reply must be [result, [clones]]")
    result, clones = reply[0], reply[1]
    if isinstance(result, bool) or not isinstance(result, int):
        raise AvatarCloneError("reply[0] must be an integer result")
    if not isinstance(clones, list):
        raise AvatarCloneError("reply[1] must be an array")
    return {"result": result, "clones": [decode_element(c) for c in clones]}


def _rank_index(record: Mapping[str, Any]) -> int:
    identity = record.get("identity")
    if not isinstance(identity, Mapping):
        identity = {}
    rank = identity.get("rank_index")
    if isinstance(rank, int) and not isinstance(rank, bool):
        return max(0, min(5, rank))
    plate = str(identity.get("rank_id") or identity.get("plate_id") or "")
    for idx, name in enumerate(RANK_LADDER):
        if name in plate:
            return idx
    return 0


def _identity_text(identity: Mapping[str, Any], key: str) -> str:
    value = identity.get(key, "")
    return value if isinstance(value, str) else ""


def _item_slot(loadout: Mapping[str, Any], index: int) -> tuple[int, int]:
    items = loadout.get("items")
    if not isinstance(items, list) or index >= len(items):
        return (-1, 1)
    item = items[index]
    if not isinstance(item, Mapping):
        return (-1, 1)
    ident = item.get("id", -1)
    level = item.get("level", 1)
    if isinstance(ident, bool) or not isinstance(ident, int):
        ident = -1
    if isinstance(level, bool) or not isinstance(level, int):
        level = 1
    return (ident, level)


def _style_milli(record: Mapping[str, Any], key: str) -> int:
    style = record.get("style")
    if not isinstance(style, Mapping):
        style = {}
    value = style.get(key, 1.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        value = 1.0
    return int(round(float(value) / STYLE_SCALE))


def _style_int(record: Mapping[str, Any], key: str) -> int:
    style = record.get("style")
    if not isinstance(style, Mapping):
        style = {}
    value = style.get(key, 5)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        value = 5
    return int(value)


def record_to_element(record: Mapping[str, Any]) -> list[Any]:
    """Map one ``mkdx-clone/1`` record onto a 24-element guest clone."""
    if not isinstance(record, Mapping):
        raise AvatarCloneError("clone record must be an object")
    schema = record.get("schema")
    if schema is not None and schema != CLONE_SCHEMA:
        raise AvatarCloneError(
            f"record schema is {schema!r}, expected {CLONE_SCHEMA}")

    identity = record.get("identity")
    if not isinstance(identity, Mapping):
        identity = {}
    loadout = record.get("loadout")
    if not isinstance(loadout, Mapping):
        loadout = {}

    name = _identity_text(identity, "name") or str(record.get("display_name") or "PLAYER")
    place = _identity_text(identity, "place_id")

    item1 = _item_slot(loadout, 0)
    item2 = _item_slot(loadout, 1)
    item3 = _item_slot(loadout, 2)

    def ident_int(key: str, default: int = 0) -> int:
        value = identity.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int):
            try:
                value = int(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                value = default
        return _guest_int(value, key)  # type: ignore[arg-type]

    avatar_raw = identity.get("avatar_id")
    avatar_id = -1 if avatar_raw is None else ident_int("avatar_id", -1)

    element = [
        _guest_text(place, "place_id", PLACE_LIMIT),
        ident_int("prefecture_id"),
        _guest_text(name, "name", NAME_LIMIT),
        ident_int("honor_id"),
        ident_int("honor_type_id"),
        ident_int("chara"),
        ident_int("chara_type"),
        ident_int("kart"),
        ident_int("kart_color"),
        avatar_id,
        # Element 10 is the unprinted 0xA8+0x5C field; keep the guest
        # constructor's -1 (structurally decoded, semantically unnamed).
        -1,
        _guest_int(item1[0], "item_id_1"),
        _guest_int(item1[1], "item_lv_1"),
        _guest_int(item2[0], "item_id_2"),
        _guest_int(item2[1], "item_lv_2"),
        _guest_int(item3[0], "item_id_3"),
        _guest_int(item3[1], "item_lv_3"),
        _guest_int(_rank_index(record), "rank"),
        _guest_int(_style_milli(record, "speed_rate"), "speed_rate"),
        _guest_int(_style_milli(record, "drift_rate"), "drift_rate"),
        _guest_int(_style_milli(record, "start_dash"), "start_dash"),
        _guest_int(_style_int(record, "intelligence"), "intelligence"),
        _guest_int(0, "friend_flag"),
        # 0xA8+0x38: base-16 integer string parsed by 0x6768A0; the runtime
        # conversion never reads it, so "0" is a faithful placeholder.
        "0",
    ]
    assert len(element) == ELEMENT_LEN
    return element


def reply_for_records(records: Iterable[Mapping[str, Any]]) -> list[Any]:
    """Build the ``[0, [element, ...]]`` body the guest expects."""
    return [0, [record_to_element(record) for record in records]]


def load_records(path: Path | str) -> list[dict[str, Any]]:
    """Load one record, a list of records, or ``{"clones": [...]}``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, Mapping) and isinstance(data.get("clones"), list):
        data = data["clones"]
    elif isinstance(data, Mapping):
        data = [data]
    if not isinstance(data, list):
        raise AvatarCloneError("fixture must be a record, a list or {clones: []}")
    records = []
    for entry in data:
        if not isinstance(entry, Mapping):
            raise AvatarCloneError("each fixture entry must be an object")
        if entry.get("schema") != CLONE_SCHEMA:
            raise AvatarCloneError(
                f"fixture entry schema is {entry.get('schema')!r}, "
                f"expected {CLONE_SCHEMA}")
        records.append(dict(entry))
    return records


def guest_reply_for_fixture(path: Path | str) -> list[Any]:
    return reply_for_records(load_records(path))


def decode_source_record(raw: bytes) -> dict[str, Any]:
    """Decode a raw 0xA8 source record (host-endian dwords, std::string SSO)."""
    if len(raw) != SOURCE_SIZE:
        raise AvatarCloneError(
            f"source record is {len(raw)} bytes, expected {SOURCE_SIZE}")
    out: dict[str, Any] = {}
    for _idx, name, kind, offset in ELEMENT_FIELDS:
        if kind == "str":
            size = struct.unpack_from("<I", raw, offset + 0x10)[0]
            cap = struct.unpack_from("<I", raw, offset + 0x14)[0]
            if cap >= 0x10:
                ptr = struct.unpack_from("<I", raw, offset)[0]
                text = "<heap string @0x%08X>" % ptr
            else:
                text = raw[offset:offset + min(size, 15)].split(b"\0", 1)[0].decode(
                    "utf-8", "replace")
            out[name] = text
        elif kind == "hex":
            out[name] = struct.unpack_from("<i", raw, offset)[0]
        else:
            out[name] = struct.unpack_from("<i", raw, offset)[0]
        out[f"{name}@0x{offset:02X}"] = out[name]
    return out


def runtime_from_source(src: Mapping[str, Any]) -> dict[str, Any]:
    """Apply the ``0x7602F0`` conversion to a decoded source record."""
    ctor = {
        "reserved_30": 0, "reserved_34": 0, "reserved_38": 0,
        "reserved_3c": 0, "namcam_frame": 0,
        "item_lv_1": 1, "item_lv_2": 1, "item_lv_3": 1,
        "reserved_98": -1,
    }
    out: dict[str, Any] = {}
    for offset, name, source, _note in RUNTIME_MAP:
        if source is None:
            out[name] = ctor.get(name)
        elif source in ("speed_rate", "drift_rate", "start_dash"):
            out[name] = round(float(src[source]) * STYLE_SCALE, 6)  # type: ignore[arg-type]
        elif source in src:
            out[name] = src[source]
        else:
            out[name] = None
        out[f"{name}@0x{offset:02X}"] = out[name]
    return out


def guest_reply_for_store(store: "CloneStore", exclude_owner: str = "",
                          limit: int = MAX_GUEST_CLONES,
                          strict: bool = False) -> list[Any]:
    """Guest body from a store: newest first, capped at three runtime slots.

    With ``strict=False`` (the server path) a record that cannot be
    represented in the guest is skipped instead of failing the reply.
    """
    elements: list[Any] = []
    for record in store.list(exclude_owner=exclude_owner):
        if len(elements) >= max(0, int(limit)):
            break
        try:
            elements.append(record_to_element(record))
        except AvatarCloneError:
            if strict:
                raise
    return [0, elements]


# ---------------------------------------------------------------------------
# file-backed store (fork equivalent of the main project's SQLite plane)
# ---------------------------------------------------------------------------

_SAFE_OWNER = re.compile(r"^[A-Za-z0-9_-]+$")


def _owner_filename(owner: str) -> str:
    if _SAFE_OWNER.match(owner) and len(owner) <= 100:
        return "%s.json" % owner
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:16]
    return "clone-%s.json" % digest


def _atomic_write(path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, f".{os.path.basename(path)}.tmp-{os.getpid()}")
    try:
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


class CloneStore:
    """One ``mkdx-clone/1`` record file per owner, plus challenge history.

    ``card_resolver(owner) -> card dict | None`` optionally refreshes the
    public name on read (the fork equivalent of the main project's live
    account refresh); recorded game-side fields are otherwise kept.
    """

    def __init__(self, clones_dir: Optional[str] = None,
                 card_resolver: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None):
        self.dir = os.path.abspath(os.path.expanduser(clones_dir or paths.CLONES))
        self.card_resolver = card_resolver
        self.skipped = 0  # unreadable files seen by the last list()

    # -- file helpers ---------------------------------------------------

    def _path_for_owner(self, owner: str) -> str:
        return os.path.join(self.dir, _owner_filename(owner))

    def _files(self) -> list[str]:
        if not os.path.isdir(self.dir):
            return []
        return [os.path.join(self.dir, n) for n in sorted(os.listdir(self.dir))
                if n.endswith(".json") and not n.startswith(".")]

    def _read_file(self, path: str) -> Optional[dict[str, Any]]:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("record"), dict):
            return None
        history = data.get("challenges_history")
        if not isinstance(history, list):
            history = []
        return {"record": data["record"], "challenges_history": history}

    def _read_owner(self, owner: str) -> Optional[dict[str, Any]]:
        path = self._path_for_owner(owner)
        if not os.path.isfile(path):
            return None
        return self._read_file(path)

    def _write_owner(self, owner: str, entry: dict[str, Any]) -> None:
        payload = json.dumps(entry, ensure_ascii=False, indent=1, sort_keys=True)
        _atomic_write(self._path_for_owner(owner), payload.encode("utf-8") + b"\n")

    def _all_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        self.skipped = 0
        for path in self._files():
            entry = self._read_file(path)
            if entry is None:
                self.skipped += 1
                continue
            record = entry["record"]
            if record.get("schema") != CLONE_SCHEMA or not record.get("clone_id"):
                self.skipped += 1
                continue
            entries.append(entry)
        entries.sort(key=lambda e: str(e["record"].get("updated_at", "")), reverse=True)
        return entries

    def _render(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        record = dict(entry["record"])  # type: ignore[arg-type]
        if self.card_resolver is not None:
            owner = str(record.get("owner_id") or record.get("account_id") or "")
            try:
                card = self.card_resolver(owner) if owner else None
            except Exception:
                card = None
            if card:
                resolved = resolved_identity_for_card(card)
                identity = record.get("identity")
                if isinstance(identity, dict):
                    identity = dict(identity)
                    identity["name"] = resolved["name"]
                    record["display_name"] = resolved["name"]
                    record["identity"] = identity
        record.setdefault("synthetic", True)
        record.setdefault("compatibility", "none")
        return record

    # -- reads ----------------------------------------------------------

    def get(self, clone_id: str) -> Optional[dict[str, Any]]:
        for entry in self._all_entries():
            if str(entry["record"].get("clone_id")) == clone_id:
                return self._render(entry)
        return None

    def get_by_owner(self, owner_id: str) -> Optional[dict[str, Any]]:
        entry = self._read_owner(owner_id) if owner_id else None
        return self._render(entry) if entry else None

    def list(self, exclude_owner: str = "") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in self._all_entries():
            record = entry["record"]
            owner = str(record.get("owner_id") or record.get("account_id") or "")
            if exclude_owner and owner == exclude_owner:
                continue
            out.append(self._render(entry))
        return out

    def history(self, clone_id: str) -> list[dict[str, Any]]:
        for entry in self._all_entries():
            if str(entry["record"].get("clone_id")) == clone_id:
                return [dict(row) for row in entry.get("challenges_history", [])
                        if isinstance(row, dict)]
        return []

    def stats(self) -> dict[str, Any]:
        entries = self._all_entries()
        return {
            "schema": CLONE_SCHEMA,
            "clones": len(entries),
            "challenges": sum(len(e.get("challenges_history", [])) for e in entries),
            "dir": self.dir,
            "skipped_files": self.skipped,
            "synthetic": True,
            "compatibility": "none",
        }

    # -- writes ---------------------------------------------------------

    def record(self, owner_id: str, payload: Mapping[str, Any],
               resolved: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        owner = str(owner_id or "").strip()
        if not owner:
            raise CloneError(422, "owner_required", "owner_id is required")
        if not isinstance(payload, Mapping):
            raise CloneError(422, "invalid_body", "clone payload must be an object")
        if resolved is None:
            resolved = default_resolved()
            if self.card_resolver is not None:
                try:
                    resolved = resolved_identity_for_card(self.card_resolver(owner))
                except Exception:
                    pass
        identity_in = payload.get("identity") if isinstance(payload.get("identity"), Mapping) else {}
        # An exported record's identity is authoritative for its own fields;
        # resolved only fills name/rank/plate defaults (main-project rule).
        style = normalize_style(payload.get("style"))
        loadout = normalize_loadout(payload.get("loadout"))
        trace = normalize_trace(payload.get("trace"))
        identity = normalize_identity(identity_in, resolved)
        trace_hash = hashlib.sha256(_canonical(trace).encode()).hexdigest()
        clone_id = "clone_" + hashlib.sha256(
            (CLONE_SCHEMA + ":" + owner).encode()).hexdigest()[:24]
        now = _now_text()

        existing = self._read_owner(owner)
        counters = {"challenges": 0, "wins": 0, "losses": 0}
        history: list[dict[str, Any]] = []
        revision = 1
        created_at = now
        if existing is not None:
            old = existing["record"]
            if str(old.get("clone_id")) != clone_id and old.get("clone_id"):
                # Keep one stable id per owner: the derived id wins.
                pass
            revision = int(old.get("revision", 1)) + 1
            created_at = str(old.get("created_at", now))
            for key in counters:
                try:
                    counters[key] = int(old.get(key, 0))
                except (TypeError, ValueError):
                    counters[key] = 0
            history = [dict(r) for r in existing.get("challenges_history", [])
                        if isinstance(r, dict)]
        else:
            # Importing an exported record preserves its counters/history.
            for key in counters:
                value = payload.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    counters[key] = value
            raw_history = payload.get("challenges_history") or payload.get("_history")
            if isinstance(raw_history, list):
                history = [dict(r) for r in raw_history if isinstance(r, dict)]
            if isinstance(payload.get("revision"), int) and payload["revision"] > 0:
                revision = int(payload["revision"])
            if isinstance(payload.get("created_at"), str) and payload["created_at"]:
                created_at = payload["created_at"]

        record: dict[str, Any] = {
            "schema": CLONE_SCHEMA,
            "clone_id": clone_id,
            "owner_id": owner,
            "account_id": owner,
            "display_name": identity["name"],
            "revision": revision,
            "identity": identity,
            "loadout": loadout,
            "style": style,
            "trace": trace,
            "source": {
                "schema": CLONE_SCHEMA,
                "game": "MK_AGP3_FINAL",
                "game_version": "1.18.16",
                "mode": int(trace["mode"]),
                "generator": "Arcade GDX clone plane (fork E7)",
                "synthetic": True,
                "compatibility": "none",
            },
            "trace_hash": trace_hash,
            "challenges": counters["challenges"],
            "wins": counters["wins"],
            "losses": counters["losses"],
            "created_at": created_at,
            "updated_at": now,
            "synthetic": True,
            "compatibility": "none",
        }
        self._write_owner(owner, {"record": record, "challenges_history": history})
        rendered = self.get(clone_id)
        if rendered is None:  # pragma: no cover - a failed write is fatal
            raise CloneError(500, "clone_store_failed", "clone was not stored")
        return rendered

    def delete(self, owner_id: str, clone_id: str = "") -> bool:
        owner = str(owner_id or "").strip()
        if not owner:
            return False
        path = self._path_for_owner(owner)
        if not os.path.isfile(path):
            return False
        if clone_id:
            entry = self._read_file(path)
            if entry is None or str(entry["record"].get("clone_id")) != clone_id:
                return False
        try:
            os.remove(path)
        except OSError:
            return False
        return True

    def challenge(self, clone_id: str, challenger_owner: str, outcome: str,
                  course_id: str = "",
                  lap_times_ms: Optional[list[Any]] = None) -> dict[str, Any]:
        target_path: Optional[str] = None
        entry: Optional[dict[str, Any]] = None
        for path in self._files():
            candidate = self._read_file(path)
            if candidate and str(candidate["record"].get("clone_id")) == clone_id:
                target_path, entry = path, candidate
                break
        if entry is None:
            raise CloneError(404, "clone_not_found", "unknown clone")
        record = entry["record"]
        owner = str(record.get("owner_id") or record.get("account_id") or "")
        challenger = str(challenger_owner or "").strip()
        if not challenger:
            raise CloneError(422, "challenger_required", "challenger owner is required")
        if challenger == owner:
            raise CloneError(409, "self_challenge",
                             "an owner cannot challenge its own clone")
        if outcome not in OUTCOMES:
            raise CloneError(422, "invalid_outcome",
                             "outcome must be one of " + ", ".join(OUTCOMES))
        course = _as_text(course_id, "course_id", MAX_COURSE)
        raw_laps = lap_times_ms if lap_times_ms is not None else []
        if not isinstance(raw_laps, list) or len(raw_laps) > MAX_LAPS:
            raise CloneError(422, "invalid_lap_times",
                             "lap_times_ms must be a list of at most %d" % MAX_LAPS)
        laps = [_as_int(value, "lap_time", 1_000, 3_600_000) for value in raw_laps]
        now = _now_text()
        challenge_row = {
            "challenge_id": "chl_" + secrets.token_hex(8),
            "clone_id": clone_id,
            "challenger_account_id": challenger,
            "challenger_owner_id": challenger,
            "outcome": outcome,
            "course_id": course,
            "lap_times_ms": laps,
            "created_at": now,
        }
        history = [dict(r) for r in entry.get("challenges_history", [])
                   if isinstance(r, dict)]
        history.append(challenge_row)
        updated = dict(record)
        updated["challenges"] = int(record.get("challenges", 0)) + 1
        updated["wins"] = int(record.get("wins", 0)) + (1 if outcome == "clone_win" else 0)
        updated["losses"] = int(record.get("losses", 0)) + (
            1 if outcome == "challenger_win" else 0)
        updated["updated_at"] = now
        assert target_path is not None
        _atomic_write(target_path, (json.dumps(
            {"record": updated, "challenges_history": history},
            ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8"))
        return {
            "challenge": challenge_row,
            "clone": self.get(clone_id),
            "synthetic": True,
            "compatibility": "none",
        }

    # -- import / export --------------------------------------------------

    @staticmethod
    def export_record(record: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in record.items()
               if k not in ("challenges_history", "_history")}
        out["schema"] = CLONE_SCHEMA
        return out

    def import_record(self, record: Mapping[str, Any],
                      owner_id: str = "") -> dict[str, Any]:
        if not isinstance(record, Mapping):
            raise CloneError(422, "invalid_body", "clone record must be an object")
        schema = record.get("schema")
        if schema is not None and schema != CLONE_SCHEMA:
            raise CloneError(422, "invalid_schema",
                             "record schema is %r, expected %s" % (schema, CLONE_SCHEMA))
        owner = (str(owner_id or "").strip()
                 or str(record.get("owner_id") or "").strip()
                 or str(record.get("account_id") or "").strip())
        if not owner:
            raise CloneError(422, "owner_required",
                             "--owner is required for a record without owner_id/account_id")
        payload = {
            "identity": record.get("identity", {}),
            "loadout": record.get("loadout", {}),
            "style": record.get("style", {}),
            "trace": record.get("trace", {}),
            "challenges": record.get("challenges", 0),
            "wins": record.get("wins", 0),
            "losses": record.get("losses", 0),
            "revision": record.get("revision", 1),
            "created_at": record.get("created_at", ""),
            "challenges_history": record.get("challenges_history", []),
        }
        resolved = default_resolved(str(record.get("display_name") or "PLAYER"))
        return self.record(owner, payload, resolved=resolved)

    def import_file(self, path: str | Path, owner_id: str = "") -> list[dict[str, Any]]:
        records = load_records(path)
        return [self.import_record(record, owner_id=owner_id) for record in records]

    def export_file(self, record: Mapping[str, Any], path: str | Path) -> str:
        payload = json.dumps(self.export_record(record), ensure_ascii=False,
                             indent=1, sort_keys=True)
        target = str(path)
        _atomic_write(target, payload.encode("utf-8") + b"\n")
        return target


def default_store(clones_dir: Optional[str] = None) -> CloneStore:
    return CloneStore(clones_dir, card_resolver=lambda owner: load_card_by_access(owner))


# ---------------------------------------------------------------------------
# CLI: agdx clone record|list|show|challenge|history|delete|import|export|
#      layout|decode-reply|decode-hex|to-guest|stats
# ---------------------------------------------------------------------------

def _load_json_file(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _parse_json_arg(text: str, name: str) -> Any:
    try:
        return json.loads(text or "{}")
    except ValueError as exc:
        raise CloneError(422, "invalid_" + name, "%s is not valid JSON: %s" % (name, exc)) from exc


def _parse_laps(text: str) -> list[int]:
    laps: list[int] = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            laps.append(int(part))
        except ValueError as exc:
            raise CloneError(422, "invalid_lap_times",
                             "lap time %r is not an integer" % part) from exc
    return laps


def _find_record(store: CloneStore, clone_id: str, owner: str) -> dict[str, Any]:
    record = None
    if clone_id:
        record = store.get(clone_id)
    elif owner:
        record = store.get_by_owner(owner)
    if record is None:
        raise CloneError(404, "clone_not_found", "unknown clone")
    return record


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agdx clone",
        description="Clone-battle records (mkdx-clone/1) for Arcade GDX.")
    ap.add_argument("--dir", default="", help="clones directory (default: config/[Clone] Dir)")
    sub = ap.add_subparsers(dest="command", required=True)

    p_record = sub.add_parser("record", help="record/replace the owner's clone")
    p_record.add_argument("--owner", default="", help="owner access code (default: active [Card])")
    p_record.add_argument("--card", default="", help="resolve identity defaults from this card")
    p_record.add_argument("--trace", default="", help="JSON file: trace object (or a body with a trace key)")
    p_record.add_argument("--laps", default="", help="comma-separated lap times in ms (trace shortcut)")
    p_record.add_argument("--course", default="")
    p_record.add_argument("--mode", type=int, default=1)
    p_record.add_argument("--style", default="{}")
    p_record.add_argument("--loadout", default="{}")
    p_record.add_argument("--identity", default="{}")

    p_list = sub.add_parser("list")
    p_list.add_argument("--exclude", default="")

    p_show = sub.add_parser("show")
    p_show.add_argument("--clone", default="")
    p_show.add_argument("--owner", default="")

    p_ch = sub.add_parser("challenge")
    p_ch.add_argument("--clone", required=True)
    p_ch.add_argument("--account", required=True, help="challenger owner access code")
    p_ch.add_argument("--outcome", required=True, choices=list(OUTCOMES))
    p_ch.add_argument("--course", default="")
    p_ch.add_argument("--laps", default="")

    p_hist = sub.add_parser("history")
    p_hist.add_argument("--clone", required=True)

    p_del = sub.add_parser("delete")
    p_del.add_argument("--owner", required=True)
    p_del.add_argument("--clone", default="")

    p_exp = sub.add_parser("export")
    p_exp.add_argument("--clone", default="")
    p_exp.add_argument("--owner", default="")
    p_exp.add_argument("--out", default="")

    p_imp = sub.add_parser("import")
    p_imp.add_argument("path")
    p_imp.add_argument("--owner", default="")

    p_guest = sub.add_parser("to-guest", help="mkdx-clone/1 file (or --store) -> guest /avatar/getData body")
    p_guest.add_argument("path", nargs="?")
    p_guest.add_argument("--store", action="store_true")
    p_guest.add_argument("--exclude", default="")
    p_guest.add_argument("--limit", type=int, default=MAX_GUEST_CLONES)
    p_guest.add_argument("--out", default="")

    p_reply = sub.add_parser("decode-reply")
    p_reply.add_argument("path")

    p_hex = sub.add_parser("decode-hex")
    p_hex.add_argument("hex")

    sub.add_parser("layout")
    sub.add_parser("stats")

    args = ap.parse_args(argv)
    try:
        cfg = read_clone_config()
        clones_dir = args.dir or cfg.clones_dir
        store = default_store(clones_dir)

        if args.command == "layout":
            print("source record 0xA8 (/avatar/getData resp[1][i])")
            for idx, name, kind, offset in ELEMENT_FIELDS:
                print(f"  [{idx:2d}] 0x{offset:02X}  {kind:<4} {name}")
            print()
            print("runtime record 0x9C ([0xEAEEA4]+0xE8+i*0x9C, written by 0x7602F0)")
            for offset, name, source, note in RUNTIME_MAP:
                src = source if source else "-"
                print(f"  0x{offset:02X}  {name:<16} <- {src:<14} {note}")
            return 0

        if args.command == "stats":
            _print_json({
                "enabled": cfg.enabled,
                "max_guest_clones": cfg.max_guest_clones,
                "ini": cfg.ini_path,
                "store": store.stats(),
                "synthetic": True,
                "compatibility": "none",
                "live_gap": "sel=34 clone challenge race not driven in the fork",
            })
            return 0

        if args.command == "record":
            owner = (args.owner or active_card_owner()).strip()
            if not owner:
                raise CloneError(422, "owner_required",
                                 "--owner is required (no active [Card] AccessCode)")
            card_access = args.card or owner
            card = load_card_by_access(card_access)
            resolved = resolved_identity_for_card(card)
            if args.trace:
                trace_data = _load_json_file(args.trace)
                if isinstance(trace_data, Mapping) and isinstance(trace_data.get("trace"), Mapping):
                    trace_data = trace_data["trace"]
            elif args.laps:
                trace_data = {
                    "course_id": args.course, "mode": args.mode,
                    "inputs": [], "lines": [],
                    "lap_times_ms": _parse_laps(args.laps), "items_used": [],
                }
            else:
                raise CloneError(422, "trace_required",
                                 "--trace FILE or --laps MS,MS... is required")
            payload = {
                "trace": trace_data,
                "style": _parse_json_arg(args.style, "style"),
                "loadout": _parse_json_arg(args.loadout, "loadout"),
                "identity": _parse_json_arg(args.identity, "identity"),
            }
            _print_json(store.record(owner, payload, resolved=resolved))
            return 0

        if args.command == "list":
            records = store.list(exclude_owner=args.exclude)
            _print_json({"clones": records, "schema": CLONE_SCHEMA,
                         "synthetic": True, "compatibility": "none"})
            return 0

        if args.command == "show":
            if not args.clone and not args.owner:
                raise CloneError(422, "clone_or_owner_required",
                                 "--clone or --owner is required")
            _print_json(_find_record(store, args.clone, args.owner))
            return 0

        if args.command == "challenge":
            _print_json(store.challenge(args.clone, args.account, args.outcome,
                                         args.course, _parse_laps(args.laps)))
            return 0

        if args.command == "history":
            _print_json({"challenges": store.history(args.clone),
                         "synthetic": True, "compatibility": "none"})
            return 0

        if args.command == "delete":
            if not store.delete(args.owner, args.clone):
                raise CloneError(404, "clone_not_found", "unknown clone")
            _print_json({"deleted": True, "owner_id": args.owner})
            return 0

        if args.command == "export":
            if not args.clone and not args.owner:
                raise CloneError(422, "clone_or_owner_required",
                                 "--clone or --owner is required")
            record = _find_record(store, args.clone, args.owner)
            exported = CloneStore.export_record(record)
            if args.out:
                store.export_file(record, args.out)
                _print_json({"exported": args.out, "clone_id": record["clone_id"]})
            else:
                _print_json(exported)
            return 0

        if args.command == "import":
            imported = store.import_file(args.path, owner_id=args.owner)
            _print_json({"imported": imported})
            return 0

        if args.command == "to-guest":
            if args.store:
                body: Any = guest_reply_for_store(
                    store, exclude_owner=args.exclude, limit=args.limit, strict=True)
            elif args.path:
                body = guest_reply_for_fixture(args.path)
            else:
                raise CloneError(422, "path_or_store_required",
                                 "give a clone JSON file or --store")
            if args.out:
                Path(args.out).write_text(
                    json.dumps(body, separators=(",", ":")) + "\n", encoding="utf-8")
                _print_json({"written": args.out, "clones": len(body[1])})
            else:
                print(json.dumps(body, separators=(",", ":")))
            return 0

        if args.command == "decode-reply":
            _print_json(decode_reply(_load_json_file(args.path)))
            return 0

        if args.command == "decode-hex":
            text = args.hex.replace(" ", "").replace("\n", "")
            try:
                raw = bytes.fromhex(text)
            except ValueError as exc:
                raise AvatarCloneError(f"not hexadecimal: {exc}") from exc
            src = decode_source_record(raw)
            _print_json({"source": src, "runtime": runtime_from_source(src)})
            return 0

        return 2  # pragma: no cover - argparse enforces the set
    except CloneError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message,
                                    "status": exc.status}},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 1
    except AvatarCloneError as exc:
        print(json.dumps({"error": {"code": "invalid_guest_clone",
                                    "message": str(exc), "status": 422}},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": {"code": "io_or_json_error",
                                    "message": str(exc), "status": 422}},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
