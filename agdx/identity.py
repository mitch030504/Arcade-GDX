#!/usr/bin/env python3
"""Local account identity, OnlineName and rank plate for Arcade GDX (C3/C4/E8).

This is the fork's independent identity plane. It is **not** a TeknoParrot
account, not TP Card Saving Online and not Namco All.Net/AMAuthd: there is no
TeknoParrot interoperability claim and no network use unless the user opts in
by configuring an account service (see below).

Where things live
-----------------
* The identity lives **on the card document itself**, in an ``identity``
  sub-object of ``recompdata/cards/<access_code>.json`` (schema
  ``arcadegdx-identity/1``). Fork cards are JSON files served by the local
  server in ``agdx/server.py`` (there is no MKBP image in the fork), so putting
  the identity on the card means the existing export/import/backup/carry-over
  paths already move identity + progress together to another machine. That is
  the local profile store behind C3 (account-backed card saving across
  machines) for the fork's card format.
* ``OnlineName`` (C4) is the explicit ``identity.online_name`` field. It is
  distinct from the card label (``name``, only for telling cards apart in the
  configurator) and from the in-game player name (``player_name``, chosen in
  the game's own name entry). Resolution order for the shown online name:
  explicit OnlineName -> in-game player name -> card label -> ``PLAYER``.
  An in-game rename therefore updates the shown name until an explicit
  OnlineName is set, and never overwrites an explicit OnlineName.
* Rank and rank plate (E8) are derived from data this store owns, with the
  same independent ladder the main project uses (our thresholds/design, not
  TeknoParrot or Namco values)::

      points = coins + 25*races + 50*wins + bonus_points

  ``coins`` comes from the guest save's displayed wallet slot
  (``/player/saveData`` row31[25] = ``/player/getData`` row32[27] =
  ``[player+0xE4]``; see ``GUEST_COIN_INDEX``). ``record_result`` applies the
  same local merit rule as the main project (first place 12, then 2 less per
  place). The plate surface is the configurator's Banapass tab plus
  ``identity show`` JSON.
* Guest rank (E8): the guest recomputes its title from the per-class counters
  at ``[0xEAEE5C]+0x21C0/+0x21EC/+0x2218/+0x2244``. The only loader of those
  counters is ``L_0075C980`` and its source is
  ``clHttpReq_CommonInfo::vector_16DC``, which no instruction in v1.18.16 ever
  populates (only the constructor, the per-request reset and the destructor
  touch it). There is therefore **no WAN response root, row slot or route**
  that can inject a rank into the guest; the rank remains a companion surface
  (GUI plate, clone record) and the guest rank is session-local.
* Guest-visible name (C4): ``/player/getData`` row32[0] is the guest's own
  player-name slot. When an explicit OnlineName is set, the fork server
  serves it there so the game's HUD, name entry and card profile show it
  without patching the guest. The in-game name stays untouched on the card.
* Race results (E8): ``/player/saveData`` carries the per-class records
  ``[class, races, wins, losses, streak]``. The server diffs them against the
  previous save of the same card and advances ``races``/``wins``/merit from
  validated increases; a position is not carried, so merit is added only for
  wins. Coin slots are not extracted: which row slot is the displayed coin is
  still open (``docs/plans/re/card-progression.md`` U4).
* Card-save revision (C3): ``identity.card_save`` records a revision and a
  SHA-256 over the saved-progress view of the card (access/chip/AMID/player
  name/data payload, timestamps excluded). A changed ``/player/saveData``
  payload bumps the revision exactly once; replaying the identical payload
  does not (the same idempotency shape as the main project's account plane).

Optional account service
------------------------
With ``[Account] ServiceUrl`` in ``mkdxhook.ini`` (or ``--service``) set by
the user, the ``login``/``create``/``remote-show``/``remote-card`` commands
talk to an independent ``/mkdx/v1`` identity service.  The fork ships its own
small service (``agdx/account_service.py``, ``run.py identity serve``); the
main project's ``services/mkdx_auth`` answers the same identity contract but
its card-save route stores MKBP images, not fork JSON cards.  The bearer
token is stored in ``<data>/identity.token.json`` (mode 0600) and **never** in
a card file, so an exported card carries no credential.

Fork-card cloud save (opt-in, off by default): with ``[Account] CardSync = 1``
and a service URL, the active card is downloaded before a game session and
uploaded after it.  ``identity sync-pull|sync-push|sync-status`` do the same by
hand and ``identity sync-config`` edits the opt-in settings.  The service
stores the whole card JSON document per account with a monotonic revision, a
whole-document hash and the saved-progress hash; the previous revisions stay
as server-side backups.  Nothing is uploaded unless the user opts in, and a
sync failure never blocks play.

TLS trust: by default Python's own trust store is used (the OS CA bundle, or
``SSL_CERT_FILE``/``SSL_CERT_DIR``).  A private/self-signed CA can be pointed
at with ``[Account] CACert = /path/ca.crt`` (or ``ARCADEGDX_ACCOUNT_CA``)
instead of installing it system-wide; the CA certificate is public, so it is
not a secret like the bearer token.

CLI (``run.py identity ...``, prints JSON)::

    identity show          --access CODE [--active]
    identity bind          --access CODE [--online-name NAME] [--account-id ID]
    identity set-online-name --access CODE --name NAME     (empty clears)
    identity result        --access CODE --position 1..8
    identity card-save     --access CODE
    identity plates        [--service URL]
    identity login         --service URL (--name NAME | --account ID) [--pin PIN] [--access CODE]
    identity create        --service URL --name NAME [--pin PIN] [--access CODE]
    identity remote-show   [--access CODE] [--apply]
    identity remote-card   --service URL --chip HEX [--access-code DIGITS]
    identity serve         [--bind HOST] [--port PORT]
    identity sync-pull     [--access CODE] [--service URL] [--force]
    identity sync-push     --access CODE [--service URL] [--expected-revision N]
    identity sync-status   [--access CODE]
    identity sync-config   [--service URL] [--card-sync on|off] [--ca-cert PATH]

Exit codes: 0 ok, 3 remote service error, 4 local/validation error.
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from . import paths

SCHEMA = "arcadegdx-identity/1"
PLATE_FAMILY = "independent-rank-plate"
MAX_ONLINE_NAME = 32
CARD_SAVE_FORMAT = "arcadegdx-card/1"
SYNC_SCHEMA = "arcadegdx-card-sync/1"

# Our own ladder, shared with the main project for consistency. Thresholds
# are rank points; labels/accents are this project's design.
RANK_LADDER: tuple[tuple[str, str, int], ...] = (
    ("rookie", "Rookie", 0),
    ("bronze", "Bronze", 100),
    ("silver", "Silver", 500),
    ("gold", "Gold", 1500),
    ("platinum", "Platinum", 4000),
    ("legend", "Legend", 10000),
)
RANK_PLATES: tuple[dict[str, Any], ...] = (
    {"plate_id": "plate-rookie", "rank_id": "rookie",
     "label": "RANK PLATE - ROOKIE", "accent": "#8b8b8b", "min_points": 0},
    {"plate_id": "plate-bronze", "rank_id": "bronze",
     "label": "RANK PLATE - BRONZE", "accent": "#b06b3c", "min_points": 100},
    {"plate_id": "plate-silver", "rank_id": "silver",
     "label": "RANK PLATE - SILVER", "accent": "#b9c2cc", "min_points": 500},
    {"plate_id": "plate-gold", "rank_id": "gold",
     "label": "RANK PLATE - GOLD", "accent": "#d9a928", "min_points": 1500},
    {"plate_id": "plate-platinum", "rank_id": "platinum",
     "label": "RANK PLATE - PLATINUM", "accent": "#6fd3d9", "min_points": 4000},
    {"plate_id": "plate-legend", "rank_id": "legend",
     "label": "RANK PLATE - LEGEND", "accent": "#d96fd3", "min_points": 10000},
)


class IdentityError(ValueError):
    """A local identity/card document cannot be used safely."""


class RemoteError(Exception):
    """The configured account service answered with an error (or none did)."""

    def __init__(self, status: int, payload: Any):
        super().__init__(str(payload))
        self.status = status
        self.payload = payload


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _now() -> int:
    return int(time.time())


def plates() -> list[dict[str, Any]]:
    return [dict(p) for p in RANK_PLATES]


def rank_for(points: int) -> tuple[str, str, int]:
    rank = RANK_LADDER[0]
    for entry in RANK_LADDER:
        if int(points) >= entry[2]:
            rank = entry
        else:
            break
    return rank


def next_rank(points: int) -> Optional[tuple[str, str, int]]:
    for entry in RANK_LADDER:
        if int(points) < entry[2]:
            return entry
    return None


def plate_for(rank_id: str) -> dict[str, Any]:
    for plate in RANK_PLATES:
        if plate["rank_id"] == rank_id:
            return dict(plate)
    return dict(RANK_PLATES[0])


def normalize_online_name(value: Any) -> str:
    """Validate an OnlineName. ``""`` clears the explicit name (fallback)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise IdentityError("online name must be text")
    text = value.strip()
    if len(text) > MAX_ONLINE_NAME:
        raise IdentityError(
            f"online name must be at most {MAX_ONLINE_NAME} characters")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise IdentityError("online name must not contain control characters")
    return text


def _stored(card: dict[str, Any]) -> dict[str, Any]:
    stored = card.get("identity")
    return stored if isinstance(stored, dict) else {}


def _save_view(card: dict[str, Any]) -> dict[str, Any]:
    """The saved-progress view hashed for card-save revisions.

    Timestamps (``*_time`` keys the fork server stamps on ``data``) are
    excluded so replaying the identical guest payload is idempotent, while
    any payload change changes the hash.
    """
    data = card.get("data") if isinstance(card.get("data"), dict) else {}
    return {
        "access_code": str(card.get("access_code", "")),
        "chip_id": str(card.get("chip_id", "")),
        "amid": _int(card.get("amid"), 0),
        "player_name": str(card.get("player_name", "")),
        "data": {k: v for k, v in data.items() if not str(k).endswith("_time")},
    }


def card_save_sha256(card: dict[str, Any]) -> str:
    canonical = json.dumps(_save_view(card), sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _new_account_id() -> str:
    return "acct_" + secrets.token_hex(8)


# ---------------------------------------------------------------------------
# identity document on a card
# ---------------------------------------------------------------------------

def ensure_identity(card: dict[str, Any], *, now: Optional[int] = None) -> dict[str, Any]:
    """Return the card's identity sub-document, creating it when absent.

    Creation is local and synthetic only (a generated account id); it uses no
    network and stores no credential.
    """
    ts = _now() if now is None else int(now)
    stored = card.get("identity")
    if not isinstance(stored, dict):
        stored = {
            "schema": SCHEMA,
            "account_id": _new_account_id(),
            "online_name": "",
            "races": 0,
            "wins": 0,
            "bonus_points": 0,
            "coins": 0,
            "bound_access_code": str(card.get("access_code", "")),
            "bound_chip_id": str(card.get("chip_id", "")),
            "created_at": ts,
            "updated_at": ts,
            "card_save": {
                "revision": 0,
                "save_sha256": card_save_sha256(card),
                "updated_at": ts,
            },
            "synthetic": True,
            "compatibility": "none",
        }
        card["identity"] = stored
    return stored


def _online_source(card: dict[str, Any], stored: dict[str, Any]) -> tuple[str, str]:
    explicit = str(stored.get("online_name") or "").strip()
    if explicit:
        return explicit[:MAX_ONLINE_NAME], "explicit"
    player = str(card.get("player_name") or "").strip()
    if player:
        return player[:MAX_ONLINE_NAME], "player"
    label = str(card.get("name") or "").strip()
    if label:
        return label[:MAX_ONLINE_NAME], "card"
    return "PLAYER", "default"


def online_name_or_player(card: dict[str, Any]) -> str:
    """Explicit OnlineName or in-game player name, else ``""`` (picker/GUI)."""
    stored = _stored(card)
    explicit = str(stored.get("online_name") or "").strip()
    if explicit:
        return explicit
    return str(card.get("player_name") or "").strip()


def resolve(card: dict[str, Any]) -> dict[str, Any]:
    """Resolve name/rank/plate for a card document. Does not mutate it."""
    stored = _stored(card)
    online, source = _online_source(card, stored)
    guest_coins = max(0, _int(stored.get("coins"), 0))
    override = stored.get("coins_override")
    override = override if isinstance(override, int) and not isinstance(override, bool) \
        and 0 <= override <= MAX_COINS else None
    coins = override if override is not None else guest_coins
    races = max(0, _int(stored.get("races"), 0))
    wins = max(0, _int(stored.get("wins"), 0))
    bonus = _int(stored.get("bonus_points"), 0)
    remote_points = stored.get("remote_rank_points")
    if isinstance(remote_points, int) and not isinstance(remote_points, bool):
        points = max(0, remote_points)
        points_source = "remote"
    else:
        points = max(0, coins + 25 * races + 50 * wins + bonus)
        points_source = "local"
    rank_id, rank_name, rank_min = rank_for(points)
    plate = plate_for(rank_id)
    nxt = next_rank(points)
    save = stored.get("card_save") if isinstance(stored.get("card_save"), dict) else {}
    return {
        "schema": SCHEMA,
        "account_id": str(stored.get("account_id") or ""),
        "online_name": online,
        "online_name_source": source,
        "name": str(card.get("player_name") or online),
        "player_name": str(card.get("player_name") or ""),
        "display_name": online,
        "rank_id": rank_id,
        "rank_name": rank_name,
        "rank_points": points,
        "rank_points_source": points_source,
        "rank_min_points": rank_min,
        "next_rank_id": nxt[0] if nxt is not None else None,
        "next_rank_points": nxt[2] if nxt is not None else None,
        "races": races,
        "wins": wins,
        "coins": coins,
        "guest_coins": guest_coins,
        "coins_override": override,
        "coins_source": "override" if override is not None else "card",
        "bonus_points": bonus,
        "points_breakdown": {
            "coins": coins,
            "races_points": 25 * races,
            "wins_points": 50 * wins,
            "bonus_points": bonus,
        },
        "plate_id": plate["plate_id"],
        "plate_label": plate["label"],
        "plate_accent": plate["accent"],
        "plate_family": PLATE_FAMILY,
        "amid": _int(card.get("amid"), 0),
        "remote_amid": _int(stored.get("remote_amid"), 0) or None,
        "access_code": str(card.get("access_code", "")),
        "card_uid": str(card.get("chip_id", "")),
        "service": str(stored.get("service") or ""),
        "card_save": {
            "revision": _int(save.get("revision"), 0),
            "save_sha256": str(save.get("save_sha256") or ""),
            "current_save_sha256": card_save_sha256(card),
            "updated_at": _int(save.get("updated_at"), 0) or None,
        },
        "synthetic": True,
        "compatibility": "none",
    }


def bind_card(card: dict[str, Any], *, account_id: str = "",
              online_name: Optional[str] = None, now: Optional[int] = None) -> dict[str, Any]:
    """Bind this exact card (access code + chip id) to an account id.

    Refuses when the card was already bound to a different access code/chip
    (the main project's bind-profile mismatch rule). Setting ``account_id``
    to a remote account id rebinds the local identity to that account.
    """
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    access = str(card.get("access_code", ""))
    chip = str(card.get("chip_id", ""))
    bound_access = str(stored.get("bound_access_code") or "")
    bound_chip = str(stored.get("bound_chip_id") or "")
    if bound_access and access and bound_access != access:
        raise IdentityError(
            "identity is bound to access code %s, not %s"
            % (bound_access, access))
    if bound_chip and chip and bound_chip.upper() != chip.upper():
        raise IdentityError("identity is bound to a different chip id")
    stored["bound_access_code"] = access
    stored["bound_chip_id"] = chip
    if account_id:
        stored["account_id"] = str(account_id).strip()
    if online_name is not None:
        stored["online_name"] = normalize_online_name(online_name)
    stored["updated_at"] = ts
    return resolve(card)


def set_online_name(card: dict[str, Any], name: Any,
                    *, now: Optional[int] = None) -> dict[str, Any]:
    """Set (or clear, with ``""``) the explicit OnlineName on a card."""
    stored = ensure_identity(card, now=now)
    stored["online_name"] = normalize_online_name(name)
    stored["updated_at"] = _now() if now is None else int(now)
    return resolve(card)


def record_result(card: dict[str, Any], position: int, course_id: str = "",
                  *, now: Optional[int] = None) -> dict[str, Any]:
    """Record one local race result (same merit rule as the main project)."""
    if isinstance(position, bool) or not isinstance(position, int):
        raise IdentityError("position must be an integer 1..8")
    if not 1 <= position <= 8:
        raise IdentityError("position must be 1..8")
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    merit = max(0, 12 - 2 * (position - 1))
    stored["races"] = max(0, _int(stored.get("races"), 0)) + 1
    stored["wins"] = max(0, _int(stored.get("wins"), 0)) + (1 if position == 1 else 0)
    stored["bonus_points"] = _int(stored.get("bonus_points"), 0) + merit
    # Local counters are the authority again until the next remote resolve.
    stored.pop("remote_rank_points", None)
    stored["updated_at"] = ts
    return resolve(card)


def stamp_save(card: dict[str, Any], *, now: Optional[int] = None) -> bool:
    """Record the current saved-progress hash/revision on the card identity.

    Returns True when the revision advanced (a changed payload). Replaying
    the identical payload is idempotent and returns False.
    """
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    save = stored.get("card_save")
    if not isinstance(save, dict):
        save = {"revision": 0, "save_sha256": "", "updated_at": ts}
        stored["card_save"] = save
        # First sight of this save: baseline it without advancing revision.
        save["save_sha256"] = card_save_sha256(card)
        return False
    current = card_save_sha256(card)
    recorded = str(save.get("save_sha256") or "")
    if not recorded:
        save["save_sha256"] = current
        save["updated_at"] = ts
        return False
    if current == recorded:
        return False
    save["revision"] = _int(save.get("revision"), 0) + 1
    save["save_sha256"] = current
    save["updated_at"] = ts
    stored["updated_at"] = ts
    return True


def note_player_registered(card: dict[str, Any],
                           *, now: Optional[int] = None) -> dict[str, Any]:
    """Ensure an identity exists when the guest registers a player on a card."""
    ensure_identity(card, now=now)
    return resolve(card)


# ---------------------------------------------------------------------------
# guest surfaces (what the Banapass/profile path can carry back to the game)
# ---------------------------------------------------------------------------

# /player/getData row32 is the guest's own player tuple.  Index 0 is the
# player name (string): L_00707CA0 serializes it first and L_0070CFD0 unpacks
# it first, and the live row starts with the name ("PLAYER").  Serving an
# explicit OnlineName there is the one guest-visible identity field that needs
# no guest patch.  Rank is NOT a row field: the guest recomputes it from the
# per-class counters it loads from the profile, and that load path is dead in
# v1.18.16 (see the module docstring).
GUEST_NAME_INDEX = 0

# /player/getData row32 -> [0xEAEE5C] player object, proven in L_0070CFD0:
#   0x0070E0ED parses row32[27] and L_00473EF0 copies it to player+0xE4
#   (0x0070E237); player+0xE4 is the persisted wallet (race Mario Coins are
#   added at 0x7E45EE; the menu mirrors it to +0x250 at 0x75D2B2 and the
#   MarioCoin scene reads that mirror at 0x74FFDF).
# /player/saveData row31 is merged into row32 as row32[i + 2] = row31[i]
# (services/mkdx_auth/wan_profile.py), so row32[27] is save row31[25].
GUEST_COIN_INDEX = 27
GUEST_COIN_SAVE_INDEX = 25
GUEST_COIN_BASE_INDEX = 26
MAX_COINS = 999_999_999

# /player/saveData[5][0] is the per-class record list
# [class, races, wins, losses, streak] (docs/plans/re/progression-economy.md).
# Results are only counted from validated records and only as deltas between
# two saves of the same card.
GUEST_CLASS_RECORD_LIST = 0
GUEST_CLASS_MAX = 13
GUEST_RESULT_LEDGER_MAX = 20


def explicit_online_name(card: dict[str, Any]) -> str:
    """The user-set OnlineName, or ``""`` (no fallback to the in-game name)."""
    stored = _stored(card)
    return str(stored.get("online_name") or "").strip()[:MAX_ONLINE_NAME]


def guest_name_override(card: dict[str, Any]) -> str:
    """Name to serve in the guest's row32[0], or ``""`` to keep the guest's."""
    return explicit_online_name(card)


def normalize_coins(value: Any) -> int:
    """Validate a coin total (0..MAX_COINS)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise IdentityError("coins must be an integer")
    if not 0 <= value <= MAX_COINS:
        raise IdentityError(f"coins must be between 0 and {MAX_COINS}")
    return int(value)


def set_coins(card: dict[str, Any], coins: Any,
              *, now: Optional[int] = None) -> dict[str, Any]:
    """Set (or clear, with ``None``) the explicit coin value served to the guest.

    Only an explicit value is served in row32[27]; without it the guest keeps
    its own saved wallet and only the companion plate uses the extracted total.
    """
    stored = ensure_identity(card, now=now)
    if coins is None:
        stored.pop("coins_override", None)
    else:
        stored["coins_override"] = normalize_coins(coins)
    stored["updated_at"] = _now() if now is None else int(now)
    return resolve(card)


def guest_coin_override(card: dict[str, Any]) -> Optional[int]:
    """Explicit coin value to serve in row32[27], or ``None`` to keep the guest's."""
    value = _stored(card).get("coins_override")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= MAX_COINS else None


def guest_save_coins(save: Any) -> Optional[int]:
    """The guest's displayed wallet from a /player/saveData body, or ``None``.

    ``save[4][25]`` is row31[25] -> row32[27] -> [player+0xE4]; malformed,
    negative or out-of-range slots are rejected rather than clamped.
    """
    try:
        value = save[4][GUEST_COIN_SAVE_INDEX]
    except (TypeError, IndexError, KeyError):
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 0 <= value <= MAX_COINS:
        return None
    return value


def observe_guest_coins(card: dict[str, Any], save: Any,
                        *, now: Optional[int] = None) -> Optional[int]:
    """Record the guest's wallet slot in the local identity.

    This is an observation of the guest's own persisted coin field, never a
    re-derivation: only a validated integer slot is accepted and an identical
    replay stores the same value.  Returns the observed value or ``None``.
    """
    value = guest_save_coins(save)
    if value is None:
        return None
    stored = ensure_identity(card, now=now)
    stored["coins"] = value
    stored["coins_seen_at"] = _now() if now is None else int(now)
    stored["updated_at"] = _now() if now is None else int(now)
    return value


def _class_records(save: Any) -> dict[int, tuple[int, int, int, int]]:
    """Validated ``{class: (races, wins, losses, streak)}`` from a save body.

    A record is accepted only when it matches the documented per-class layout:
    five integers, class 0..13, non-negative counters and ``wins <= races``
    (a race is counted before a win).  Malformed or duplicated records are
    ignored rather than guessed at.
    """
    out: dict[int, tuple[int, int, int, int]] = {}
    try:
        entries = save[5][GUEST_CLASS_RECORD_LIST]
    except (TypeError, IndexError, KeyError):
        return out
    if not isinstance(entries, list):
        return out
    for entry in entries:
        if not isinstance(entry, list) or len(entry) < 5:
            continue
        vals = entry[:5]
        if any(isinstance(v, bool) or not isinstance(v, int) for v in vals):
            continue
        cls, races, wins, losses, streak = vals
        if not 0 <= cls <= GUEST_CLASS_MAX:
            continue
        if min(races, wins, losses, streak) < 0:
            continue
        if wins > races:
            continue
        if cls in out:
            continue
        out[cls] = (races, wins, losses, streak)
    return out


def observe_guest_save(card: dict[str, Any], previous: Any, current: Any,
                       *, now: Optional[int] = None) -> dict[str, Any]:
    """Advance local identity counters from two guest saves of this card.

    The guest persists its race results through ``/player/saveData`` at the
    end of the credit, so the per-class record deltas are an observation of
    the guest's own counters, not a re-derivation of its scoring.  Only
    increases of validated records are applied; replays (no delta), profile
    resets (negative delta) and inconsistent records are ignored.

    A finish position (2..8) is not carried by the save, so merit is added
    only for a win: the first-place 12 points of the shared rule.  Merit for
    other places is deliberately not guessed.

    Returns a summary (empty when nothing was counted).
    """
    old = _class_records(previous)
    new = _class_records(current)
    if not old or not new:
        return {}
    d_races = d_wins = 0
    classes: list[dict[str, int]] = []
    for cls, (races, wins, _losses, _streak) in sorted(new.items()):
        before = old.get(cls)
        if before is None:
            continue                      # first save of this class: baseline
        dr = races - before[0]
        dw = wins - before[1]
        if dr < 0 or dw < 0 or dw > dr:
            continue                      # reset or not a plausible result delta
        if dr or dw:
            classes.append({"class": cls, "races": dr, "wins": dw})
            d_races += dr
            d_wins += dw
    if not d_races and not d_wins:
        return {}
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    merit = 12 * d_wins
    stored["races"] = max(0, _int(stored.get("races"), 0)) + d_races
    stored["wins"] = max(0, _int(stored.get("wins"), 0)) + d_wins
    stored["bonus_points"] = _int(stored.get("bonus_points"), 0) + merit
    # A local result is the authority again until the next remote resolve.
    stored.pop("remote_rank_points", None)
    stored["updated_at"] = ts
    ledger = stored.get("guest_results")
    if not isinstance(ledger, list):
        ledger = []
    ledger.append({"at": ts, "races": d_races, "wins": d_wins,
                   "merit": merit, "classes": classes})
    stored["guest_results"] = ledger[-GUEST_RESULT_LEDGER_MAX:]
    summary = {"races": d_races, "wins": d_wins, "merit": merit,
               "classes": classes,
               "rank_points": resolve(card)["rank_points"]}
    return summary


def apply_remote_identity(card: dict[str, Any], remote: dict[str, Any],
                          *, service: str = "",
                          now: Optional[int] = None) -> dict[str, Any]:
    """Adopt an identity resolved by the opt-in account service.

    The remote ``display_name`` becomes the explicit OnlineName and the
    remote rank points become authoritative until the next local result.
    The fork card's own AMID (the guest-facing authority) is never
    overwritten; a differing remote AMID is kept as ``remote_amid``.
    """
    if not isinstance(remote, dict) or not remote.get("account_id"):
        raise IdentityError("remote identity has no account_id")
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    stored["account_id"] = str(remote["account_id"])
    name = normalize_online_name(remote.get("display_name") or remote.get("name") or "")
    if name:
        stored["online_name"] = name
    if isinstance(remote.get("races"), int) and not isinstance(remote.get("races"), bool):
        stored["races"] = max(0, remote["races"])
    if isinstance(remote.get("wins"), int) and not isinstance(remote.get("wins"), bool):
        stored["wins"] = max(0, remote["wins"])
    points = remote.get("rank_points")
    if isinstance(points, int) and not isinstance(points, bool):
        stored["remote_rank_points"] = max(0, points)
    if isinstance(remote.get("coins"), int) and not isinstance(remote.get("coins"), bool):
        stored["coins"] = max(0, remote["coins"])
    remote_amid = remote.get("amid")
    if isinstance(remote_amid, int) and not isinstance(remote_amid, bool) \
            and remote_amid != _int(card.get("amid"), 0):
        stored["remote_amid"] = remote_amid
    if service:
        stored["service"] = service.rstrip("/")
    stored["bound_access_code"] = str(card.get("access_code", ""))
    stored["bound_chip_id"] = str(card.get("chip_id", ""))
    stored["updated_at"] = ts
    return resolve(card)


# ---------------------------------------------------------------------------
# card file store (one card document per file, as in agdx/server.py)
# ---------------------------------------------------------------------------

def card_path(cards_dir: str | Path, access_code: str) -> Path:
    return Path(cards_dir) / f"{access_code}.json"


def load_card(cards_dir: str | Path, access_code: str) -> Optional[dict[str, Any]]:
    path = card_path(cards_dir, access_code)
    try:
        with open(path, encoding="utf-8") as fh:
            card = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(card, dict) or not card.get("access_code"):
        return None
    card["_file"] = str(path)
    return card


def write_card(cards_dir: str | Path, card: dict[str, Any]) -> Path:
    """Atomically write one card document (identity included, ``_file`` out)."""
    path = card_path(cards_dir, str(card["access_code"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {k: v for k, v in card.items() if k != "_file"}
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def online_name_for_access(access_code: str,
                           cards_dir: Optional[str | Path] = None) -> str:
    """Resolved OnlineName for the active card, or ``""`` when unknown.

    Used by the world seat display name: WorldName (INI) still wins, then
    this, then the card label, then the hostname.
    """
    access = str(access_code or "").strip()
    if not access:
        return ""
    card = load_card(cards_dir or paths.CARDS, access)
    if card is None:
        return ""
    return resolve(card)["online_name"]


def read_ini_value(ini_path: str | Path, section: str, key: str,
                   default: str = "") -> str:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(ini_path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return default
    return str(cp.get(section, key, fallback=default) or "").strip()


def read_service_url(ini_path: Optional[str | Path] = None) -> str:
    """Opt-in account service URL: env wins, then [Account] ServiceUrl."""
    env = str(os.environ.get("ARCADEGDX_ACCOUNT_SERVICE") or "").strip()
    if env:
        return env.rstrip("/")
    return read_ini_value(ini_path or paths.INI, "Account", "ServiceUrl").rstrip("/")


def read_ca_file(ini_path: Optional[str | Path] = None) -> str:
    """Optional TLS CA bundle for the account service.

    Env ``ARCADEGDX_ACCOUNT_CA`` wins, then ``[Account] CACert``.  Empty means
    Python's default trust store: the OS CA bundle (or ``SSL_CERT_FILE`` /
    ``SSL_CERT_DIR`` when set), so a publicly trusted certificate needs no
    configuration at all and a private CA can be installed system-wide instead
    of naming it here.
    """
    env = str(os.environ.get("ARCADEGDX_ACCOUNT_CA") or "").strip()
    if env:
        return os.path.expanduser(env)
    value = read_ini_value(ini_path or paths.INI, "Account", "CACert")
    return os.path.expanduser(value.strip()) if value.strip() else ""


def active_access_code(ini_path: Optional[str | Path] = None) -> str:
    return read_ini_value(ini_path or paths.INI, "Card", "AccessCode")


# ---------------------------------------------------------------------------
# remote token store (never in a card file; mode 0600)
# ---------------------------------------------------------------------------

def token_store_path(data_dir: Optional[str | Path] = None) -> Path:
    if data_dir is None:
        return Path(paths.IDENTITY_TOKEN)
    return Path(data_dir) / "identity.token.json"


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                dir=str(path.parent))
    try:
        if hasattr(os, "fchmod"):   # not available on Windows
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_token_store(store_path: str | Path, *, service: str, account_id: str,
                     token: str, expires_at: int = 0) -> Path:
    path = Path(store_path)
    doc = {
        "schema": "arcadegdx-identity-token/1",
        "service": str(service).rstrip("/"),
        "account_id": str(account_id),
        "token": str(token),
        "expires_at": int(expires_at or 0),
    }
    _atomic_write_bytes(path, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
    return path


def load_token_store(store_path: str | Path) -> dict[str, Any]:
    try:
        with open(store_path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def clear_token_store(store_path: str | Path) -> bool:
    """Log out: remove the stored bearer token.  True when a file was removed."""
    try:
        Path(store_path).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise IdentityError(f"could not remove {store_path}: {exc}") from exc


# ---------------------------------------------------------------------------
# opt-in fork-card cloud save state (never holds a token)
# ---------------------------------------------------------------------------

def card_sync_enabled(ini_path: Optional[str | Path] = None) -> bool:
    """``[Account] CardSync`` opt-in; off unless explicitly enabled."""
    value = read_ini_value(ini_path or paths.INI, "Account", "CardSync", "0")
    return value.strip().lower() in ("1", "true", "yes", "on", "y")


def account_settings(ini_path: Optional[str | Path] = None) -> dict[str, Any]:
    """The ``[Account]`` opt-in settings in effect (never a token)."""
    ini = Path(ini_path) if ini_path is not None else Path(paths.INI)
    return {
        "service_url": read_service_url(ini),
        "card_sync": card_sync_enabled(ini),
        "ca_file": read_ca_file(ini),
    }


def write_account_settings(ini_path: str | Path, *,
                           service_url: Optional[str] = None,
                           card_sync: Optional[bool] = None,
                           ca_file: Optional[str] = None) -> dict[str, Any]:
    """Edit only the given ``[Account]`` keys of mkdxhook.ini.

    The rest of the INI is kept.  This never writes a credential: the bearer
    token lives in ``identity.token.json`` (0600), never in the INI or a card.
    ``None`` leaves a key alone; an empty string removes ServiceUrl/CACert.
    """
    path = Path(ini_path)
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
    if not cp.has_section("Account"):
        cp.add_section("Account")
    if service_url is not None:
        value = str(service_url).strip().rstrip("/")
        if value:
            cp.set("Account", "ServiceUrl", value)
        else:
            cp.remove_option("Account", "ServiceUrl")
    if card_sync is not None:
        cp.set("Account", "CardSync", "1" if card_sync else "0")
    if ca_file is not None:
        value = os.path.expanduser(str(ca_file).strip())
        if value:
            cp.set("Account", "CACert", value)
        else:
            cp.remove_option("Account", "CACert")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                              dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            cp.write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return account_settings(path)


def sync_state_path(data_dir: Optional[str | Path] = None) -> Path:
    return Path(data_dir) / "card-sync.json" if data_dir is not None \
        else Path(paths.DATA) / "card-sync.json"


def load_sync_state(path: str | Path) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def save_sync_state(path: str | Path, document: dict[str, Any]) -> None:
    _atomic_write_bytes(
        Path(path),
        (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def card_document_sha256(card: dict[str, Any]) -> str:
    """SHA-256 of the whole card document (the loader's ``_file`` excluded)."""
    document = {k: v for k, v in card.items() if k != "_file"}
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _backup_card_file(cards_dir: str | Path, card: dict[str, Any],
                      now: Optional[int] = None) -> str:
    """Copy the current card file under ``cards/backup/cardsync-<time>/``."""
    source = card_path(cards_dir, str(card["access_code"]))
    stamp = time.strftime("%Y%m%d-%H%M%S",
                          time.localtime(_now() if now is None else int(now)))
    target_dir = Path(cards_dir) / "backup" / ("cardsync-" + stamp)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    if target.exists():
        target = target_dir / (source.stem + "-" + secrets.token_hex(2) + ".json")
    shutil.copy2(source, target)
    return str(target)


# ---------------------------------------------------------------------------
# opt-in remote identity client (/mkdx/v1 contract of services/mkdx_auth
# and the fork's agdx/account_service.py)
# ---------------------------------------------------------------------------

class RemoteClient:
    """Minimal client for the independent identity service.

    ``opener`` is injectable for tests; it must behave like
    ``urllib.request.urlopen`` (return a context manager with ``read()``).
    """

    def __init__(self, service: str, token: str = "",
                 opener: Optional[Callable[..., Any]] = None,
                 timeout: float = 10.0, ca_file: str = ""):
        self.service = str(service or "").rstrip("/")
        if not self.service:
            raise RemoteError(0, {"error": "no account service configured "
                                          "(set [Account] ServiceUrl or --service)"})
        self.token = str(token or "")
        self._opener = opener or urllib.request.urlopen
        self.timeout = timeout
        # Optional private CA bundle ([Account] CACert); empty = default trust.
        self.ca_file = str(ca_file or "")

    def ssl_context(self) -> Optional[ssl.SSLContext]:
        """TLS context for the configured CA bundle, or None (default trust)."""
        if not self.ca_file:
            return None
        path = Path(os.path.expanduser(self.ca_file))
        if not path.is_file():
            raise IdentityError(f"CA certificate not found: {self.ca_file}")
        try:
            return ssl.create_default_context(cafile=str(path))
        except (ssl.SSLError, OSError) as exc:
            raise IdentityError(
                f"CA certificate is not a valid PEM file: {self.ca_file}: {exc}"
            ) from exc

    def request(self, method: str, path: str, body: Any = None,
                token: Optional[str] = None) -> Any:
        url = self.service + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        use_token = self.token if token is None else token
        if use_token:
            headers["Authorization"] = "Bearer " + use_token
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        kwargs: dict[str, Any] = {"timeout": self.timeout}
        context = self.ssl_context()
        if context is not None:
            kwargs["context"] = context
        try:
            with self._opener(req, **kwargs) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read() if hasattr(exc, "read") else b""
            finally:
                close = getattr(exc, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = raw.decode("utf-8", "replace")
            raise RemoteError(exc.code, payload) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise RemoteError(0, {"error": str(exc)}) from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise RemoteError(0, {"error": f"unparsable service reply: {exc}"}) from exc

    def create_account(self, display_name: str, pin: str = "") -> Any:
        return self.request("POST", "/mkdx/v1/accounts",
                            {"display_name": display_name, "pin": pin})

    def login(self, identifier: str, pin: str = "") -> Any:
        return self.request("POST", "/mkdx/v1/identity/login",
                            {"account_id": identifier, "pin": pin})

    def identity(self) -> Any:
        return self.request("GET", "/mkdx/v1/identity")

    def plates(self) -> Any:
        return self.request("GET", "/mkdx/v1/identity/plates")

    def card_identity(self, chip_id: str, access_code: str = "") -> Any:
        path = "/mkdx/v1/identity/card?chip_uid=" + urllib.parse.quote(str(chip_id))
        if access_code:
            path += "&access_code=" + urllib.parse.quote(str(access_code))
        return self.request("GET", path)

    def record_result(self, position: int, course_id: str = "") -> Any:
        return self.request("POST", "/mkdx/v1/identity/result",
                            {"position": position, "course_id": course_id})

    def bind_card(self, account_id: str, chip_id: str, access_code: str) -> Any:
        path = "/mkdx/v1/accounts/%s/cards" % urllib.parse.quote(str(account_id))
        return self.request("POST", path,
                            {"card_uid": chip_id, "access_code": access_code})

    def card_save(self, account_id: str) -> Any:
        """Download the account's saved fork-card document (revision + card)."""
        path = "/mkdx/v1/accounts/%s/card-save" % urllib.parse.quote(
            str(account_id))
        return self.request("GET", path)

    def upload_card_save(self, account_id: str, card: dict[str, Any],
                         expected_revision: int,
                         card_format: str = CARD_SAVE_FORMAT) -> Any:
        """Upload one fork card with optimistic revision concurrency.

        A changed card with a stale ``expected_revision`` is answered with
        ``409 card_save_conflict``; replaying the stored card is idempotent.
        """
        path = "/mkdx/v1/accounts/%s/card-save" % urllib.parse.quote(
            str(account_id))
        return self.request("POST", path, {
            "card": {k: v for k, v in card.items() if k != "_file"},
            "format": card_format,
            "expected_revision": int(expected_revision),
        })


# ---------------------------------------------------------------------------
# opt-in fork-card cloud save (client side)
# ---------------------------------------------------------------------------

def _sync_service_account(client: RemoteClient, store_path: Path,
                          account_id: str = "") -> str:
    doc = load_token_store(store_path)
    account = str(account_id or doc.get("account_id") or "")
    if not account:
        remote = client.identity()
        account = str((remote or {}).get("account_id") or "") \
            if isinstance(remote, dict) else ""
    if not account:
        raise RemoteError(0, {"error": "the service returned no account id"})
    return account


def _sync_entry(state: dict[str, Any], access: str, account_id: str,
                service: str) -> dict[str, Any]:
    cards = state.get("cards")
    entry = cards.get(str(access)) if isinstance(cards, dict) else None
    if not isinstance(entry, dict):
        return {}
    if str(entry.get("account_id") or "") != str(account_id):
        return {}
    if str(entry.get("service") or "").rstrip("/") != str(service).rstrip("/"):
        return {}
    return entry


def _sync_record(state: dict[str, Any], access: str,
                 **fields: Any) -> None:
    state["schema"] = SYNC_SCHEMA
    cards = state.get("cards")
    if not isinstance(cards, dict):
        cards = {}
        state["cards"] = cards
    entry = cards.get(str(access))
    if not isinstance(entry, dict):
        entry = {}
    entry.update(fields)
    cards[str(access)] = entry


def sync_push(cards_dir: str | Path, access_code: str, service: str,
              token: str, *, expected_revision: Optional[int] = None,
              data_dir: Optional[str | Path] = None,
              store_path: Optional[str | Path] = None,
              account_id: str = "", ca_file: str = "",
              now: Optional[int] = None) -> dict[str, Any]:
    """Upload the active fork card to the account service.

    The card's own save revision/hash are stamped first (one bump for a
    changed guest payload), then the whole card JSON goes up with the last
    service revision this machine saw.  A stale revision is a service
    conflict, not an overwrite.
    """
    access = str(access_code or "").strip()
    if not access:
        raise IdentityError("no card selected (pass --access CODE or --active)")
    card = load_card(cards_dir, access)
    if card is None:
        raise IdentityError(f"card {access} not found in {cards_dir}")
    client = RemoteClient(service, token=token, ca_file=ca_file)
    store = Path(store_path) if store_path is not None \
        else token_store_path(data_dir)
    account = _sync_service_account(client, store, account_id)
    state_path = sync_state_path(data_dir)
    state = load_sync_state(state_path)
    entry = _sync_entry(state, access, account, client.service)
    ts = _now() if now is None else int(now)
    stored = ensure_identity(card, now=ts)
    stored["account_id"] = account
    stamp_save(card, now=ts)
    write_card(cards_dir, card)
    expected = int(expected_revision) if expected_revision is not None \
        else int(entry.get("revision", 0) or 0)
    reply = client.upload_card_save(account, card, expected)
    if not isinstance(reply, dict):
        raise RemoteError(0, {"error": "the service returned no card-save reply"})
    save_hash = card_save_sha256(card)
    returned_save = str(reply.get("save_sha256") or "")
    if returned_save and returned_save != save_hash:
        raise RemoteError(0, {"error":
                              "the service stored a different save hash"})
    card_hash = str(reply.get("card_sha256") or card_document_sha256(card))
    revision = int(reply.get("revision", 0) or 0)
    _sync_record(state, access, account_id=account, service=client.service,
                 revision=revision, card_sha256=card_hash,
                 save_sha256=returned_save or save_hash, synced_at=ts)
    save_sync_state(state_path, state)
    return {
        "pushed": True,
        "idempotent": bool(reply.get("idempotent")),
        "account_id": account,
        "service": client.service,
        "access_code": access,
        "revision": revision,
        "expected_revision": expected,
        "card_sha256": card_hash,
        "save_sha256": returned_save or save_hash,
        "synthetic": True,
        "compatibility": "none",
    }


def sync_pull(cards_dir: str | Path, service: str, token: str, *,
              access_code: str = "", force: bool = False,
              data_dir: Optional[str | Path] = None,
              store_path: Optional[str | Path] = None,
              account_id: str = "", ca_file: str = "",
              now: Optional[int] = None) -> dict[str, Any]:
    """Download the account's fork card, refusing to discard unsynced work.

    A local card that changed since the last sync (or that was never synced)
    is preserved unless ``force`` is set; a replaced file is backed up under
    ``cards/backup/cardsync-<time>/`` first.
    """
    client = RemoteClient(service, token=token, ca_file=ca_file)
    store = Path(store_path) if store_path is not None \
        else token_store_path(data_dir)
    account = _sync_service_account(client, store, account_id)
    try:
        remote = client.card_save(account)
    except RemoteError as exc:
        if exc.status == 404:
            return {"pulled": False, "enabled": True,
                    "reason": "no card saved on the service",
                    "account_id": account, "service": client.service}
        raise
    card = remote.get("card") if isinstance(remote, dict) else None
    if not isinstance(card, dict) or not card.get("access_code"):
        raise RemoteError(0, {"error": "the service returned no card document"})
    card = {k: v for k, v in card.items() if k != "_file"}
    if str(remote.get("card_sha256") or "") \
            and str(remote["card_sha256"]) != card_document_sha256(card):
        raise RemoteError(0, {"error":
                              "the service card does not match its card_sha256"})
    remote_save = card_save_sha256(card)
    if str(remote.get("save_sha256") or "") \
            and str(remote["save_sha256"]) != remote_save:
        raise RemoteError(0, {"error":
                              "the service card does not match its save_sha256"})
    remote_access = str(card["access_code"])
    if access_code and str(access_code) != remote_access:
        raise IdentityError("the service has card %s, not %s"
                            % (remote_access, access_code))
    local = load_card(cards_dir, remote_access)
    state_path = sync_state_path(data_dir)
    state = load_sync_state(state_path)
    entry = _sync_entry(state, remote_access, account, client.service)
    ts = _now() if now is None else int(now)
    revision = int(remote.get("revision", 0) or 0)
    backup = ""
    if local is not None:
        local_chip = str(local.get("chip_id", "")).upper()
        remote_chip = str(card.get("chip_id", "")).upper()
        if local_chip != remote_chip and not force:
            raise IdentityError(
                "local card %s belongs to %s, not %s; pass --force to replace "
                "it" % (remote_access, local_chip, remote_chip))
        if card_save_sha256(local) == remote_save:
            _sync_record(state, remote_access, account_id=account,
                         service=client.service, revision=revision,
                         card_sha256=card_document_sha256(card),
                         save_sha256=remote_save, synced_at=ts)
            save_sync_state(state_path, state)
            return {"pulled": False, "enabled": True,
                    "reason": "already up to date",
                    "account_id": account, "service": client.service,
                    "access_code": remote_access, "revision": revision}
        if str(entry.get("card_sha256") or "") != card_document_sha256(local) \
                and not force:
            raise IdentityError(
                "local card %s has changes that were not synced; pass "
                "--force to replace it with the service revision %d"
                % (remote_access, revision))
        backup = _backup_card_file(cards_dir, local, now=ts)
    write_card(cards_dir, card)
    _sync_record(state, remote_access, account_id=account,
                 service=client.service, revision=revision,
                 card_sha256=card_document_sha256(card),
                 save_sha256=remote_save, synced_at=ts)
    save_sync_state(state_path, state)
    return {"pulled": True, "enabled": True, "account_id": account,
            "service": client.service, "access_code": remote_access,
            "revision": revision, "backup": backup,
            "card_sha256": card_document_sha256(card),
            "save_sha256": remote_save,
            "synthetic": True, "compatibility": "none"}


def _auto_sync_service(ini_path: Optional[str | Path],
                       data_dir: Optional[str | Path]) -> tuple[Any, str, str, Path, str]:
    ini = Path(ini_path) if ini_path is not None else Path(paths.INI)
    store = token_store_path(data_dir)
    if not card_sync_enabled(ini):
        return ini, "", "", store, ""
    service = read_service_url(ini)
    doc = load_token_store(store)
    token = str(doc.get("token") or "")
    if service and token \
            and str(doc.get("service") or "").rstrip("/") != service.rstrip("/"):
        token = ""
    return ini, service, token, store, read_ca_file(ini)


def auto_sync_pull(ini_path: Optional[str | Path] = None,
                   cards_dir: Optional[str | Path] = None,
                   data_dir: Optional[str | Path] = None) -> dict[str, Any]:
    """Session-start download when ``[Account] CardSync`` is opted in.

    No network happens without the opt-in, a ServiceUrl and a stored token.
    """
    ini, service, token, _store, ca_file = _auto_sync_service(ini_path, data_dir)
    if not card_sync_enabled(ini):
        return {"enabled": False}
    if not service:
        return {"enabled": False, "reason": "no account service configured"}
    if not token:
        return {"enabled": True,
                "reason": "no stored identity token for this service"}
    return sync_pull(cards_dir or paths.CARDS, service, token,
                     data_dir=data_dir, ca_file=ca_file)


def auto_sync_push(ini_path: Optional[str | Path] = None,
                   cards_dir: Optional[str | Path] = None,
                   data_dir: Optional[str | Path] = None) -> dict[str, Any]:
    """Session-end upload when ``[Account] CardSync`` is opted in."""
    ini, service, token, _store, ca_file = _auto_sync_service(ini_path, data_dir)
    if not card_sync_enabled(ini):
        return {"enabled": False}
    if not service:
        return {"enabled": False, "reason": "no account service configured"}
    access = active_access_code(ini)
    if not access:
        return {"enabled": True, "reason": "no active card"}
    if not token:
        return {"enabled": True,
                "reason": "no stored identity token for this service"}
    return sync_push(cards_dir or paths.CARDS, access, service, token,
                     data_dir=data_dir, ca_file=ca_file)


def sync_phase(status: dict[str, Any],
               remote: Optional[dict[str, Any]] = None) -> str:
    """Short state of one card's sync, for the settings window and the CLI.

    One of ``disabled``, ``no-service``, ``no-token``,
    ``token-other-service``, ``never-synced``, ``local-changes``,
    ``remote-ahead``, ``remote-behind``, ``remote-empty``, ``conflict`` or
    ``in-sync``.  ``remote`` is a card-save reply (or ``{"revision": None}``
    for a 404); omit it when the service was not queried.
    """
    if not status.get("enabled"):
        return "disabled"
    service = str(status.get("service") or "").rstrip("/")
    if not service:
        return "no-service"
    if not status.get("token_stored"):
        return "no-token"
    token_service = str(status.get("token_service") or "").rstrip("/")
    if token_service and token_service != service:
        return "token-other-service"
    local_changed = bool(status.get("local_changed"))
    last = status.get("last_revision")
    if remote is None:
        if last is None:
            return "never-synced"
        return "local-changes" if local_changed else "in-sync"
    revision = remote.get("revision") if isinstance(remote, dict) else None
    if revision is None:
        if last is not None:
            return "remote-empty"
        return "local-changes" if local_changed else "never-synced"
    revision = int(revision)
    if last is None:
        return "conflict" if local_changed else "remote-ahead"
    last = int(last)
    if revision > last:
        return "conflict" if local_changed else "remote-ahead"
    if revision < last:
        return "remote-behind"
    return "local-changes" if local_changed else "in-sync"


def sync_status(*, ini_path: Optional[str | Path] = None,
                cards_dir: Optional[str | Path] = None,
                data_dir: Optional[str | Path] = None,
                store_path: Optional[str | Path] = None,
                access_code: str = "", service: str = "") -> dict[str, Any]:
    """Local CardSync state (no network, no token text).

    Reads the INI, the card, the sync state file and only the token store's
    non-secret metadata, so it is safe to show in the settings window.
    """
    ini = Path(ini_path) if ini_path is not None else Path(paths.INI)
    cards = Path(cards_dir) if cards_dir is not None else Path(paths.CARDS)
    store = Path(store_path) if store_path is not None else token_store_path(data_dir)
    svc = str(service or read_service_url(ini)).rstrip("/")
    access = str(access_code or active_access_code(ini))
    card = load_card(cards, access) if access else None
    resolved = resolve(card) if card else None
    state_path = sync_state_path(data_dir)
    state = load_sync_state(state_path)
    entries = state.get("cards") if isinstance(state.get("cards"), dict) else {}
    entry = entries.get(access) if access else None
    entry = entry if isinstance(entry, dict) else {}
    token_doc = load_token_store(store)
    last_revision = entry.get("revision")
    last_revision = last_revision if isinstance(last_revision, int) \
        and not isinstance(last_revision, bool) else None
    last_save = str(entry.get("save_sha256") or "")
    local_save = resolved["card_save"]["current_save_sha256"] if resolved else ""
    out: dict[str, Any] = {
        "enabled": card_sync_enabled(ini),
        "service": svc,
        "service_url": svc,
        "ca_file": read_ca_file(ini),
        "access_code": access,
        "card_name": str(card.get("name") or "") if card else "",
        "token_stored": bool(str(token_doc.get("token") or "")),
        "token_account_id": str(token_doc.get("account_id") or ""),
        "token_service": str(token_doc.get("service") or "").rstrip("/"),
        "token_expires_at": _int(token_doc.get("expires_at"), 0) or None,
        "local_revision": resolved["card_save"]["revision"] if resolved else None,
        "local_save_sha256": local_save,
        "last_revision": last_revision,
        "last_save_sha256": last_save,
        "last_synced_at": _int(entry.get("synced_at"), 0) or None,
        "last_account_id": str(entry.get("account_id") or ""),
        "local_changed": bool(entry) and bool(local_save) and local_save != last_save,
        "state_file": str(state_path),
        # kept for callers of the older sync-status JSON
        "local_card_save": resolved["card_save"] if resolved else None,
        "last_sync": entry or None,
        "synthetic": True,
        "compatibility": "none",
    }
    out["phase"] = sync_phase(out)
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _pop_value(argv: list[str], flag: str) -> Optional[str]:
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            value = argv[i + 1]
            del argv[i:i + 2]
            return value
        if a.startswith(flag + "="):
            value = a.split("=", 1)[1]
            argv.pop(i)
            return value
    return None


def _print(payload: Any) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False))


def _load_selected(args: argparse.Namespace, cards_dir: Path,
                   ini_path: Path) -> dict[str, Any]:
    access = str(getattr(args, "access", "") or "")
    if getattr(args, "active", False) or not access:
        access = active_access_code(ini_path)
    if not access:
        raise IdentityError("no card selected (pass --access CODE or --active)")
    if not re.fullmatch(r"[0-9A-Za-z_-]+", access):
        raise IdentityError("access code has unsafe characters")
    card = load_card(cards_dir, access)
    if card is None:
        raise IdentityError(f"card {access} not found in {cards_dir}")
    return card


def _service_for(args: argparse.Namespace, ini_path: Path) -> str:
    return str(getattr(args, "service", "") or read_service_url(ini_path)).rstrip("/")


def _login_and_stamp(client: RemoteClient, identifier: str, pin: str,
                     card: Optional[dict[str, Any]], cards_dir: Path,
                     store: Path) -> dict[str, Any]:
    reply = client.login(identifier, pin)
    if not isinstance(reply, dict) or not reply.get("token"):
        raise RemoteError(0, {"error": "login reply has no token"})
    identity = reply.get("identity") or {}
    save_token_store(store, service=client.service,
                     account_id=str(identity.get("account_id") or ""),
                     token=str(reply["token"]),
                     expires_at=_int(reply.get("expires_at"), 0))
    out: dict[str, Any] = {"identity": identity,
                           "expires_at": reply.get("expires_at"),
                           "token_stored": str(store)}
    if card is not None:
        client.token = str(reply["token"])
        resolved = apply_remote_identity(card, identity, service=client.service)
        write_card(cards_dir, card)
        out["card_identity"] = resolved
        out["access_code"] = str(card.get("access_code", ""))
    return out


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agdx identity", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def card_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--access", default="")
        sp.add_argument("--active", action="store_true",
                        help="use the [Card] AccessCode from mkdxhook.ini")

    show = sub.add_parser("show", help="resolve local identity/rank/plate for a card")
    card_args(show)
    bind = sub.add_parser("bind", help="bind a card to a local (or remote) account id")
    card_args(bind)
    bind.add_argument("--online-name", default=None)
    bind.add_argument("--account-id", default="")
    bind.set_defaults(handler=_cmd_bind)
    setname = sub.add_parser("set-online-name", help="set/clear the explicit OnlineName")
    card_args(setname)
    setname.add_argument("--name", required=True)
    setname.set_defaults(handler=_cmd_set_online_name)
    setcoins = sub.add_parser(
        "set-coins", help="set/clear the coin value served to the guest (row32[27])")
    card_args(setcoins)
    setcoins.add_argument("--coins", required=True,
                          help="0..999999999, or empty to keep the guest's wallet")
    setcoins.set_defaults(handler=_cmd_set_coins)
    result = sub.add_parser("result", help="record a local race result (position 1..8)")
    card_args(result)
    result.add_argument("--position", type=int, required=True)
    result.add_argument("--course", default="")
    result.set_defaults(handler=_cmd_result)
    save = sub.add_parser("card-save", help="show local card-save revision/hash state")
    card_args(save)
    save.set_defaults(handler=_cmd_card_save)
    plates_sp = sub.add_parser("plates", help="rank plate catalog (local, or remote with --service)")
    plates_sp.add_argument("--service", default="")
    plates_sp.set_defaults(handler=_cmd_plates)

    login = sub.add_parser("login", help="log in to the opt-in account service")
    card_args(login)
    login.add_argument("--service", default="")
    login.add_argument("--name", default="")
    login.add_argument("--account", default="")
    login.add_argument("--pin", default="")
    login.set_defaults(handler=_cmd_login)
    create = sub.add_parser("create", help="create an account on the opt-in service")
    card_args(create)
    create.add_argument("--service", default="")
    create.add_argument("--name", required=True)
    create.add_argument("--pin", default="")
    create.set_defaults(handler=_cmd_create)
    remote_show = sub.add_parser("remote-show",
                                 help="resolve identity from the stored token")
    card_args(remote_show)
    remote_show.add_argument("--service", default="")
    remote_show.add_argument("--apply", action="store_true",
                             help="stamp the resolved identity onto the card")
    remote_show.set_defaults(handler=_cmd_remote_show)
    remote_card = sub.add_parser("remote-card",
                                 help="resolve identity by chip/access on the service")
    remote_card.add_argument("--service", default="")
    remote_card.add_argument("--chip", required=True)
    remote_card.add_argument("--access-code", default="")
    remote_card.set_defaults(handler=_cmd_remote_card)

    serve_sp = sub.add_parser(
        "serve", help="run the fork's own /mkdx/v1 account + card-save service")
    serve_sp.add_argument("--bind", default="127.0.0.1")
    serve_sp.add_argument("--port", type=int, default=8080)
    serve_sp.set_defaults(handler=_cmd_serve)

    def sync_args(sp: argparse.ArgumentParser, need_card: bool) -> None:
        if need_card:
            card_args(sp)
        else:
            sp.add_argument("--access", default="")
        sp.add_argument("--service", default="")
        sp.add_argument("--token", default="")
        sp.add_argument("--account", default="")
        sp.add_argument("--pin", default="")

    sync_push_sp = sub.add_parser(
        "sync-push", help="upload the active card to the opt-in account service")
    sync_args(sync_push_sp, need_card=True)
    sync_push_sp.add_argument("--expected-revision", type=int, default=None)
    sync_push_sp.set_defaults(handler=_cmd_sync_push)
    sync_pull_sp = sub.add_parser(
        "sync-pull", help="download the account's card from the service")
    sync_args(sync_pull_sp, need_card=False)
    sync_pull_sp.add_argument("--force", action="store_true")
    sync_pull_sp.set_defaults(handler=_cmd_sync_pull)
    sync_status_sp = sub.add_parser(
        "sync-status", help="local card-sync config and revision state")
    sync_status_sp.add_argument("--access", default="")
    sync_status_sp.add_argument("--service", default="")
    sync_status_sp.set_defaults(handler=_cmd_sync_status)
    sync_config_sp = sub.add_parser(
        "sync-config", help="edit [Account] ServiceUrl/CardSync/CACert (never the token)")
    sync_config_sp.add_argument("--service", default=None)
    sync_config_sp.add_argument("--card-sync", choices=("on", "off"), default=None)
    sync_config_sp.add_argument("--ca-cert", default=None)
    sync_config_sp.set_defaults(handler=_cmd_sync_config)

    show.set_defaults(handler=_cmd_show)
    save.set_defaults(handler=_cmd_card_save)
    return parser


def _cmd_show(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    _print(resolve(_load_selected(args, cards_dir, ini_path)))
    return 0


def _cmd_card_save(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    card = _load_selected(args, cards_dir, ini_path)
    resolved = resolve(card)
    _print({
        "access_code": resolved["access_code"],
        "account_id": resolved["account_id"],
        "card_save": resolved["card_save"],
        "in_sync": resolved["card_save"]["save_sha256"]
                   == resolved["card_save"]["current_save_sha256"],
        "synthetic": True,
        "compatibility": "none",
    })
    return 0


def _cmd_bind(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    card = _load_selected(args, cards_dir, ini_path)
    resolved = bind_card(card, account_id=args.account_id,
                         online_name=args.online_name)
    write_card(cards_dir, card)
    _print(resolved)
    return 0


def _cmd_set_online_name(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    card = _load_selected(args, cards_dir, ini_path)
    resolved = set_online_name(card, args.name)
    write_card(cards_dir, card)
    _print(resolved)
    return 0


def _cmd_set_coins(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    card = _load_selected(args, cards_dir, ini_path)
    raw = str(args.coins or "").strip()
    try:
        value = int(raw) if raw else None
    except ValueError:
        raise IdentityError("coins must be an integer 0..%d" % MAX_COINS)
    resolved = set_coins(card, value)
    write_card(cards_dir, card)
    _print(resolved)
    return 0


def _cmd_result(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    card = _load_selected(args, cards_dir, ini_path)
    resolved = record_result(card, args.position, args.course)
    write_card(cards_dir, card)
    _print(resolved)
    return 0


def _cmd_plates(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    if service:
        _print(RemoteClient(service, ca_file=read_ca_file(ini_path)).plates())
    else:
        _print({"family": PLATE_FAMILY, "plates": plates(),
                "synthetic": True, "compatibility": "none"})
    return 0


def _cmd_login(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    identifier = str(args.account or args.name or "").strip()
    if not identifier:
        raise IdentityError("login needs --account or --name")
    card = _load_selected(args, cards_dir, ini_path) \
        if (args.access or args.active) else None
    _print(_login_and_stamp(RemoteClient(service, ca_file=read_ca_file(ini_path)),
                            identifier, args.pin, card, cards_dir, store))
    return 0


def _cmd_create(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    client = RemoteClient(service, ca_file=read_ca_file(ini_path))
    created = client.create_account(args.name, args.pin)
    out: dict[str, Any] = {"account": created}
    card = _load_selected(args, cards_dir, ini_path) \
        if (args.access or args.active) else None
    if card is not None:
        account_id = str(created.get("account_id") or "") \
            if isinstance(created, dict) else ""
        chip = str(card.get("chip_id") or "")
        access = str(card.get("access_code") or "")
        if account_id and chip and access:
            client.bind_card(account_id, chip, access)
        out["login"] = _login_and_stamp(client, account_id, args.pin,
                                        card, cards_dir, store)
    _print(out)
    return 0


def _cmd_remote_show(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    stored = load_token_store(store)
    service = _service_for(args, ini_path) or str(stored.get("service") or "")
    client = RemoteClient(service, token=str(stored.get("token") or ""),
                          ca_file=read_ca_file(ini_path))
    identity = client.identity()
    out: dict[str, Any] = {"identity": identity}
    if args.access or args.active:
        card = _load_selected(args, cards_dir, ini_path)
        resolved = apply_remote_identity(card, identity, service=client.service)
        out["card_identity"] = resolved
        if args.apply:
            write_card(cards_dir, card)
            out["applied"] = True
    _print(out)
    return 0


def _cmd_remote_card(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    _print(RemoteClient(service, ca_file=read_ca_file(ini_path))
           .card_identity(args.chip, args.access_code))
    return 0


def _cmd_serve(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    from . import account_service
    return account_service.serve(bind=args.bind, port=args.port,
                                 data_dir=cards_dir.parent)


def _sync_token(args: argparse.Namespace, ini_path: Path, store: Path,
                service: str, ca_file: str = "") -> str:
    """Explicit token, the stored token for this service, or a fresh login."""
    token = str(getattr(args, "token", "") or "")
    if token:
        return token
    stored = load_token_store(store)
    current = str(stored.get("token") or "")
    if current and str(stored.get("service") or "").rstrip("/") \
            == service.rstrip("/"):
        return current
    account = str(getattr(args, "account", "") or "")
    if not account:
        raise IdentityError(
            "no stored identity token; run identity login or pass "
            "--token/--account")
    reply = RemoteClient(service, ca_file=ca_file).login(
        account, getattr(args, "pin", ""))
    if not isinstance(reply, dict) or not reply.get("token"):
        raise RemoteError(0, {"error": "login reply has no token"})
    ident = reply.get("identity") or {}
    save_token_store(store, service=service,
                     account_id=str(ident.get("account_id") or ""),
                     token=str(reply["token"]),
                     expires_at=_int(reply.get("expires_at"), 0))
    return str(reply["token"])


def _cmd_sync_push(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    ca_file = read_ca_file(ini_path)
    access = str(args.access or (active_access_code(ini_path)
                                 if args.active else ""))
    token = _sync_token(args, ini_path, store, service, ca_file=ca_file)
    _print(sync_push(cards_dir, access, service, token,
                     expected_revision=args.expected_revision,
                     store_path=store, ca_file=ca_file))
    return 0


def _cmd_sync_pull(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    service = _service_for(args, ini_path)
    ca_file = read_ca_file(ini_path)
    token = _sync_token(args, ini_path, store, service, ca_file=ca_file)
    _print(sync_pull(cards_dir, service, token,
                     access_code=str(args.access or ""),
                     force=bool(args.force), store_path=store,
                     ca_file=ca_file))
    return 0


def _cmd_sync_status(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    _print(sync_status(ini_path=ini_path, cards_dir=cards_dir,
                       data_dir=cards_dir.parent, store_path=store,
                       access_code=str(args.access or ""),
                       service=str(args.service or "")))
    return 0


def _cmd_sync_config(args, cards_dir: Path, ini_path: Path, store: Path) -> int:
    _print(write_account_settings(
        ini_path,
        service_url=args.service,
        card_sync=None if args.card_sync is None else args.card_sync == "on",
        ca_file=args.ca_cert))
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    data_dir = _pop_value(argv, "--data-dir")
    ini_opt = _pop_value(argv, "--ini")
    data = Path(os.path.abspath(os.path.expanduser(data_dir))) \
        if data_dir else Path(paths.DATA)
    cards_dir = data / "cards"
    ini_path = Path(ini_opt) if ini_opt else Path(paths.INI)
    store = token_store_path(data)
    args = build_parser().parse_args(argv)
    try:
        return int(args.handler(args, cards_dir, ini_path, store))
    except IdentityError as exc:
        print(json.dumps({"error": str(exc), "status": "local"},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 4
    except RemoteError as exc:
        payload = exc.payload
        print(json.dumps({"error": payload, "status": exc.status},
                         indent=2, sort_keys=True), file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
