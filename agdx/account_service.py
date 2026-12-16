#!/usr/bin/env python3
"""Independent account service for Arcade GDX (``/mkdx/v1``) with fork-card saves.

The fork's cards are JSON documents (``recompdata/cards/<access>.json``),
served by the local Banapass server in ``agdx/server.py``; they are not MKBP
card images.  This small service is the fork-side counterpart of the main
project's ``services/mkdx_auth`` identity plane: it answers the subset of the
``/mkdx/v1`` contract the fork client uses (create/login/identity/plates/card
binding) and adds a **fork-card save** endpoint that stores one whole card
document per account with a monotonic revision, a whole-document SHA-256 and
the saved-progress SHA-256.

It is **not** TeknoParrot's account or Card Saving Online, not Namco All.Net
and not AMAuthd; there is no interoperability claim.  The guest's WAN shapes
are untouched: this is a host-side companion service.

Storage is one SQLite database (``<data>/account-service/account.db`` by
default).  Every accepted save is written in one transaction; the previous
revision is kept in a bounded backup table.  Tokens are stored only as
SHA-256 digests and are never written to a card file.

Run it with::

    python3 run.py identity serve --bind 127.0.0.1 --port 8080

HTTP contract (all JSON)::

    GET  /healthz
    POST /mkdx/v1/accounts                     {display_name, pin}
    GET  /mkdx/v1/accounts/{id}
    POST /mkdx/v1/accounts/{id}/cards           {card_uid, access_code}
    POST /mkdx/v1/identity/login               {account_id|display_name, pin}
    GET  /mkdx/v1/identity                     (Bearer)
    GET  /mkdx/v1/identity/plates
    GET  /mkdx/v1/identity/card?chip_uid=..&access_code=..
    GET  /mkdx/v1/identity/accounts/{id}
    POST /mkdx/v1/identity/result              (Bearer) {position, course_id}
    GET  /mkdx/v1/accounts/{id}/card-save      (Bearer)
    POST /mkdx/v1/accounts/{id}/card-save      (Bearer)
         {card, format, expected_revision}

The card-save reply carries ``revision``, ``card_sha256`` and
``save_sha256``; a stale ``expected_revision`` with changed progress is a
``409 card_save_conflict`` and an identical replay is ``200`` with
``"idempotent": true`` (it never advances the revision twice).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import signal
import sqlite3
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional
from urllib.parse import parse_qs, urlsplit

from . import identity

LOGGER = logging.getLogger("agdx.account")

CARD_FORMAT = "arcadegdx-card/1"
MAX_NAME = 32
MAX_PIN = 32
MAX_CARD_BYTES = 1 << 20
MAX_BODY_BYTES = MAX_CARD_BYTES + (64 << 10)
TOKEN_TTL_SECONDS = 30 * 24 * 3600
BACKUPS_KEPT = 5
AMID_BASE = 2_000_001
ACCESS_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    account_id   TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    pin_hash     TEXT NOT NULL DEFAULT '',
    amid         INTEGER NOT NULL UNIQUE,
    races        INTEGER NOT NULL DEFAULT 0,
    wins         INTEGER NOT NULL DEFAULT 0,
    bonus_points INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS accounts_name_nocase_idx
    ON accounts(display_name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS account_cards (
    card_uid     TEXT PRIMARY KEY,
    access_code  TEXT NOT NULL UNIQUE,
    account_id   TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    bound_at     TEXT NOT NULL,
    last_seen_at TEXT
);
CREATE INDEX IF NOT EXISTS account_cards_account_idx
    ON account_cards(account_id);

CREATE TABLE IF NOT EXISTS account_tokens (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS account_tokens_account_idx
    ON account_tokens(account_id, expires_at);

-- One fork card document (JSON) per account.  revision is the optimistic
-- concurrency token; save_sha256 is the saved-progress view hash (timestamps
-- excluded, same view as agdx/identity.py) and card_sha256 hashes the whole
-- stored document.  Not an MKBP image and not a TeknoParrot schema.
CREATE TABLE IF NOT EXISTS card_saves (
    account_id  TEXT PRIMARY KEY REFERENCES accounts(account_id) ON DELETE CASCADE,
    revision    INTEGER NOT NULL DEFAULT 0,
    card_format TEXT NOT NULL,
    card_json   TEXT NOT NULL,
    card_sha256 TEXT NOT NULL,
    save_sha256 TEXT NOT NULL,
    access_code TEXT NOT NULL,
    chip_id     TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- Bounded history of replaced revisions (the backup of an accepted save).
CREATE TABLE IF NOT EXISTS card_save_backups (
    account_id  TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    card_json   TEXT NOT NULL,
    card_sha256 TEXT NOT NULL,
    save_sha256 TEXT NOT NULL,
    saved_at    TEXT NOT NULL,
    PRIMARY KEY (account_id, revision)
);
"""


class ApiError(Exception):
    """An HTTP-visible service error (status, machine code, message)."""

    def __init__(self, status: int, code: str, message: str,
                 details: Optional[dict[str, Any]] = None):
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def public_card(card: dict[str, Any]) -> dict[str, Any]:
    """The card document without the loader's transient ``_file`` key."""
    return {k: v for k, v in card.items() if k != "_file"}


def card_document_sha256(card: dict[str, Any]) -> str:
    return hashlib.sha256(
        _canonical_json(public_card(card)).encode("utf-8")).hexdigest()


def card_save_sha256(card: dict[str, Any]) -> str:
    return identity.card_save_sha256(public_card(card))


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _pin_hash(account_id: str, pin: str) -> str:
    if not pin:
        return ""
    return hashlib.pbkdf2_hmac(
        "sha256", str(pin).encode("utf-8"),
        ("agdx-account:" + str(account_id)).encode("utf-8"), 120_000).hex()


def _verify_pin(account_id: str, pin: str, stored: str) -> bool:
    if not stored:
        return False
    return secrets.compare_digest(_pin_hash(account_id, pin), stored)


def _text(value: Any, limit: int = 128) -> str:
    text = str(value if value is not None else "").strip()
    if len(text) > limit:
        raise ApiError(422, "field_too_long",
                       "a field is longer than %d characters" % limit)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ApiError(422, "invalid_text",
                       "a field contains control characters")
    return text


def _access_code(value: Any) -> str:
    access = str(value or "").strip()
    if not ACCESS_RE.fullmatch(access):
        raise ApiError(422, "invalid_access_code",
                       "access_code must be 1..64 letters, digits, '_' or '-'")
    return access


def _chip_id(value: Any) -> str:
    chip = str(value or "").strip().upper()
    if not chip:
        raise ApiError(422, "invalid_card_uid", "card_uid is required")
    if len(chip) > 128 or not re.fullmatch(r"[0-9A-Z_-]+", chip):
        raise ApiError(422, "invalid_card_uid",
                       "card_uid must be 1..128 letters, digits, '_' or '-'")
    return chip


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------

class AccountStore:
    """SQLite-backed accounts, card bindings, tokens and fork-card saves."""

    def __init__(self, db_path: str | Path,
                 token_ttl: int = TOKEN_TTL_SECONDS):
        self.db_path = Path(db_path)
        self.token_ttl = int(token_ttl)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- accounts -------------------------------------------------------
    def _account_row(self, conn: sqlite3.Connection,
                     account_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM accounts WHERE account_id = ?",
            (str(account_id),)).fetchone()
        if row is None:
            raise ApiError(404, "account_not_found", "unknown account")
        return row

    def create_account(self, display_name: str, pin: str = "") -> dict[str, Any]:
        name = _text(display_name, MAX_NAME)
        if not name:
            raise ApiError(422, "invalid_display_name",
                           "display_name is required")
        pin = str(pin or "")
        if pin and not 4 <= len(pin) <= MAX_PIN:
            raise ApiError(422, "invalid_pin",
                           "pin must be empty or 4..32 characters")
        account_id = "acct_" + secrets.token_hex(8)
        now = _now_text()
        try:
            with self._write() as conn:
                row = conn.execute(
                    "SELECT COALESCE(MAX(amid), ?) + 1 AS amid FROM accounts",
                    (AMID_BASE - 1,)).fetchone()
                conn.execute(
                    "INSERT INTO accounts(account_id, display_name, pin_hash,"
                    " amid, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (account_id, name, _pin_hash(account_id, pin),
                     int(row["amid"]), now, now))
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, "account_exists",
                           "display name is already in use") from exc
        return self.account_payload(account_id)

    def account_payload(self, account_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = self._account_row(conn, account_id)
            card = conn.execute(
                "SELECT * FROM account_cards WHERE account_id = ?",
                (str(account_id),)).fetchone()
        finally:
            conn.close()
        return {
            "account_id": str(row["account_id"]),
            "display_name": str(row["display_name"]),
            "amid": int(row["amid"]),
            "races": int(row["races"]),
            "wins": int(row["wins"]),
            "bonus_points": int(row["bonus_points"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "card": self._card_payload(card),
            "synthetic": True,
            "compatibility": "none",
        }

    @staticmethod
    def _card_payload(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
        if row is None:
            return None
        return {
            "card_uid": str(row["card_uid"]),
            "access_code": str(row["access_code"]),
            "account_id": str(row["account_id"]),
            "bound_at": str(row["bound_at"]),
            "last_seen_at": row["last_seen_at"],
        }

    def bind_card(self, account_id: str, card_uid: str,
                  access_code: str) -> dict[str, Any]:
        chip = _chip_id(card_uid)
        access = _access_code(access_code)
        now = _now_text()
        with self._write() as conn:
            account = self._account_row(conn, account_id)
            by_chip = conn.execute(
                "SELECT * FROM account_cards WHERE card_uid = ?",
                (chip,)).fetchone()
            by_access = conn.execute(
                "SELECT * FROM account_cards WHERE access_code = ?",
                (access,)).fetchone()
            for row in (by_chip, by_access):
                if row is not None and str(row["account_id"]) != str(
                        account["account_id"]):
                    raise ApiError(409, "card_bound_elsewhere",
                                   "the card is bound to another account")
            if by_chip is not None and str(by_chip["access_code"]) != access:
                raise ApiError(409, "card_access_mismatch",
                               "card_uid is bound to another access code")
            if by_access is not None and str(by_access["card_uid"]) != chip:
                raise ApiError(409, "card_chip_mismatch",
                               "access_code is bound to another card_uid")
            if by_chip is None:
                conn.execute(
                    "INSERT INTO account_cards(card_uid, access_code,"
                    " account_id, bound_at, last_seen_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (chip, access, str(account["account_id"]), now, now))
            else:
                conn.execute(
                    "UPDATE account_cards SET last_seen_at = ?"
                    " WHERE card_uid = ?", (now, chip))
            row = conn.execute(
                "SELECT * FROM account_cards WHERE card_uid = ?",
                (chip,)).fetchone()
        return {"card": self._card_payload(row), "synthetic": True,
                "compatibility": "none"}

    def card_for_chip(self, chip_id: str) -> Optional[sqlite3.Row]:
        conn = self._connect()
        try:
            return conn.execute(
                "SELECT * FROM account_cards WHERE card_uid = ?",
                (_chip_id(chip_id),)).fetchone()
        finally:
            conn.close()

    def account_id_for_chip(self, chip_id: str) -> Optional[str]:
        row = self.card_for_chip(chip_id)
        return str(row["account_id"]) if row is not None else None

    # -- identity -------------------------------------------------------
    def identity_payload(self, account_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            account = self._account_row(conn, account_id)
            card = conn.execute(
                "SELECT * FROM account_cards WHERE account_id = ?",
                (str(account_id),)).fetchone()
            saved = conn.execute(
                "SELECT card_json FROM card_saves WHERE account_id = ?",
                (str(account_id),)).fetchone()
        finally:
            conn.close()
        player_name = ""
        if saved is not None:
            try:
                card_doc = json.loads(str(saved["card_json"]))
                if isinstance(card_doc, dict):
                    player_name = str(card_doc.get("player_name") or "")
            except ValueError:
                player_name = ""
        races = max(0, int(account["races"]))
        wins = max(0, int(account["wins"]))
        bonus = int(account["bonus_points"])
        points = max(0, 25 * races + 50 * wins + bonus)
        rank_id, rank_name, rank_min = identity.rank_for(points)
        plate = identity.plate_for(rank_id)
        nxt = identity.next_rank(points)
        return {
            "account_id": str(account["account_id"]),
            "amid": int(account["amid"]),
            "name": player_name or str(account["display_name"]),
            "display_name": str(account["display_name"]),
            "rank_id": rank_id,
            "rank_name": rank_name,
            "rank_points": points,
            "rank_min_points": rank_min,
            "next_rank_id": nxt[0] if nxt is not None else None,
            "next_rank_points": nxt[2] if nxt is not None else None,
            "races": races,
            "wins": wins,
            "plate_id": plate["plate_id"],
            "plate_label": plate["label"],
            "plate_accent": plate["accent"],
            "plate_family": identity.PLATE_FAMILY,
            "card_uid": str(card["card_uid"]) if card is not None else "",
            "synthetic": True,
            "compatibility": "none",
        }

    def login(self, identifier: str, pin: str = "") -> dict[str, Any]:
        text = str(identifier or "").strip()
        if not text:
            raise ApiError(422, "invalid_account",
                           "account_id or display_name is required")
        conn = self._connect()
        try:
            account = conn.execute(
                "SELECT * FROM accounts WHERE account_id = ?",
                (text,)).fetchone()
            if account is None:
                account = conn.execute(
                    "SELECT * FROM accounts WHERE display_name = ?"
                    " COLLATE NOCASE ORDER BY created_at LIMIT 1",
                    (text,)).fetchone()
        finally:
            conn.close()
        if account is None:
            raise ApiError(401, "invalid_credentials",
                           "account or PIN does not match")
        stored = str(account["pin_hash"] or "")
        if stored:
            if not pin or not _verify_pin(str(account["account_id"]), pin,
                                         stored):
                raise ApiError(401, "invalid_credentials",
                               "account or PIN does not match")
        elif pin:
            raise ApiError(401, "invalid_credentials",
                           "account or PIN does not match")
        token = secrets.token_urlsafe(32)
        expires_at = int(time.time()) + max(1, self.token_ttl)
        now = _now_text()
        with self._write() as conn:
            conn.execute("DELETE FROM account_tokens WHERE expires_at <= ?",
                         (int(time.time()),))
            conn.execute(
                "INSERT INTO account_tokens(token_hash, account_id,"
                " created_at, expires_at, revoked_at) VALUES (?, ?, ?, ?, NULL)",
                (_token_hash(token), str(account["account_id"]), now,
                 expires_at))
        return {
            "token": token,
            "expires_at": expires_at,
            "identity": self.identity_payload(str(account["account_id"])),
            "synthetic": True,
            "compatibility": "none",
        }

    def authenticate(self, token: str) -> sqlite3.Row:
        text = str(token or "").strip()
        if not text:
            raise ApiError(401, "invalid_token", "an identity token is required")
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM account_tokens WHERE token_hash = ?",
                (_token_hash(text),)).fetchone()
            if row is None:
                raise ApiError(401, "invalid_token", "unknown identity token")
            if row["revoked_at"]:
                raise ApiError(401, "token_revoked",
                               "identity token was revoked")
            if int(row["expires_at"]) <= int(time.time()):
                raise ApiError(401, "token_expired",
                               "identity token expired")
            return self._account_row(conn, str(row["account_id"]))
        finally:
            conn.close()

    def record_result(self, account_id: str, position: Any,
                      course_id: str = "") -> dict[str, Any]:
        if isinstance(position, bool) or not isinstance(position, int) \
                or not 1 <= position <= 8:
            raise ApiError(422, "invalid_position",
                           "position must be an integer 1..8")
        merit = max(0, 12 - 2 * (position - 1))
        with self._write() as conn:
            self._account_row(conn, account_id)
            conn.execute(
                "UPDATE accounts SET races = races + 1, wins = wins + ?,"
                " bonus_points = bonus_points + ?, updated_at = ?"
                " WHERE account_id = ?",
                (1 if position == 1 else 0, merit, _now_text(),
                 str(account_id)))
        return self.identity_payload(account_id)

    # -- fork card saves ------------------------------------------------
    @staticmethod
    def _snapshot(row: sqlite3.Row,
                  backups: list[int]) -> dict[str, Any]:
        card = json.loads(str(row["card_json"]))
        return {
            "account_id": str(row["account_id"]),
            "revision": int(row["revision"]),
            "format": str(row["card_format"]),
            "card": card,
            "card_sha256": str(row["card_sha256"]),
            "save_sha256": str(row["save_sha256"]),
            "access_code": str(row["access_code"]),
            "chip_id": str(row["chip_id"]),
            "updated_at": str(row["updated_at"]),
            "backups": backups,
            "synthetic": True,
            "compatibility": "none",
        }

    def card_save_snapshot(self, account_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            self._account_row(conn, account_id)
            row = conn.execute(
                "SELECT * FROM card_saves WHERE account_id = ?",
                (str(account_id),)).fetchone()
            if row is None:
                raise ApiError(404, "card_save_not_found",
                               "this account has no saved fork card")
            backups = [int(r["revision"]) for r in conn.execute(
                "SELECT revision FROM card_save_backups WHERE account_id = ?"
                " ORDER BY revision DESC", (str(account_id),))]
        finally:
            conn.close()
        return self._snapshot(row, backups)

    @staticmethod
    def _validated_card(body: dict[str, Any]) -> dict[str, Any]:
        card = body.get("card")
        if not isinstance(card, dict):
            raise ApiError(422, "invalid_card",
                           "card must be a JSON object")
        card = public_card(card)
        _access_code(card.get("access_code"))
        _chip_id(card.get("chip_id"))
        amid = card.get("amid", 0)
        if isinstance(amid, bool) or not isinstance(amid, int) or amid < 0:
            raise ApiError(422, "invalid_card", "card.amid must be an integer >= 0")
        if isinstance(card.get("data"), dict):
            for key in card["data"]:
                if not isinstance(key, str):
                    raise ApiError(422, "invalid_card",
                                   "card.data keys must be text")
        if len(_canonical_json(card).encode("utf-8")) > MAX_CARD_BYTES:
            raise ApiError(413, "card_too_large",
                           "the card document is larger than %d bytes"
                           % MAX_CARD_BYTES)
        return card

    def save_card(self, account_id: str, body: dict[str, Any]) -> dict[str, Any]:
        card = self._validated_card(body)
        card_format = str(body.get("format") or CARD_FORMAT)
        if card_format != CARD_FORMAT:
            raise ApiError(422, "unsupported_format",
                           "format must be %s" % CARD_FORMAT)
        expected = body.get("expected_revision")
        if isinstance(expected, bool) or not isinstance(expected, int) \
                or expected < 0:
            raise ApiError(422, "invalid_revision",
                           "expected_revision must be an integer >= 0")
        access = str(card["access_code"])
        chip = str(card["chip_id"]).upper()
        card_hash = card_document_sha256(card)
        save_hash = card_save_sha256(card)
        serialized = _canonical_json(card)
        now = _now_text()
        idempotent = False
        with self._write() as conn:
            account = self._account_row(conn, account_id)
            bound = conn.execute(
                "SELECT * FROM account_cards WHERE account_id = ?",
                (str(account["account_id"]),)).fetchone()
            if bound is None:
                other = conn.execute(
                    "SELECT * FROM account_cards WHERE card_uid = ?"
                    " OR access_code = ?", (chip, access)).fetchone()
                if other is not None:
                    raise ApiError(409, "card_bound_elsewhere",
                                   "the card is bound to another account")
                conn.execute(
                    "INSERT INTO account_cards(card_uid, access_code,"
                    " account_id, bound_at, last_seen_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (chip, access, str(account["account_id"]), now, now))
            elif str(bound["card_uid"]) != chip \
                    or str(bound["access_code"]) != access:
                raise ApiError(
                    409, "card_mismatch",
                    "the card does not match the account's bound card",
                    {"bound_card_uid": str(bound["card_uid"]),
                     "bound_access_code": str(bound["access_code"])})
            else:
                conn.execute(
                    "UPDATE account_cards SET last_seen_at = ?"
                    " WHERE card_uid = ?", (now, chip))

            current = conn.execute(
                "SELECT * FROM card_saves WHERE account_id = ?",
                (str(account["account_id"]),)).fetchone()
            if current is not None and save_hash == str(
                    current["save_sha256"]):
                # Same saved-progress view: a safe retry (or a metadata-only
                # edit such as OnlineName). Never advances the revision twice.
                idempotent = True
                if card_hash != str(current["card_sha256"]):
                    conn.execute(
                        "UPDATE card_saves SET card_json = ?, card_sha256 = ?,"
                        " updated_at = ? WHERE account_id = ?",
                        (serialized, card_hash, now,
                         str(account["account_id"])))
            else:
                current_revision = int(current["revision"]) if current else 0
                if expected != current_revision:
                    raise ApiError(
                        409, "card_save_conflict",
                        "the account card changed since the expected revision",
                        {"current_revision": current_revision,
                         "current_save_sha256":
                             str(current["save_sha256"]) if current else "",
                         "current_card_sha256":
                             str(current["card_sha256"]) if current else ""})
                if current is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO card_save_backups("
                        " account_id, revision, card_json, card_sha256,"
                        " save_sha256, saved_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (str(account["account_id"]),
                         int(current["revision"]),
                         str(current["card_json"]),
                         str(current["card_sha256"]),
                         str(current["save_sha256"]), now))
                    keep = [int(r["revision"]) for r in conn.execute(
                        "SELECT revision FROM card_save_backups"
                        " WHERE account_id = ? ORDER BY revision DESC",
                        (str(account["account_id"]),))]
                    for old in keep[BACKUPS_KEPT:]:
                        conn.execute(
                            "DELETE FROM card_save_backups"
                            " WHERE account_id = ? AND revision = ?",
                            (str(account["account_id"]), old))
                revision = current_revision + 1
                conn.execute(
                    "INSERT OR REPLACE INTO card_saves("
                    " account_id, revision, card_format, card_json,"
                    " card_sha256, save_sha256, access_code, chip_id,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (str(account["account_id"]), revision, card_format,
                     serialized, card_hash, save_hash, access, chip, now))
            row = conn.execute(
                "SELECT * FROM card_saves WHERE account_id = ?",
                (str(account["account_id"]),)).fetchone()
            backups = [int(r["revision"]) for r in conn.execute(
                "SELECT revision FROM card_save_backups WHERE account_id = ?"
                " ORDER BY revision DESC", (str(account["account_id"]),))]
        reply = self._snapshot(row, backups)
        reply["idempotent"] = idempotent
        return reply


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ArcadeGDXAccount/1"

    @property
    def app(self) -> "AccountService":
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        LOGGER.debug("%s - %s", self.address_string(), fmt % args)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _bearer(self) -> str:
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return ""

    def _body(self) -> Optional[dict[str, Any]]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return None
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ApiError(400, "bad_request",
                           "invalid Content-Length") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large",
                           "request body is too large")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return None
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "invalid_json",
                           "request body must be JSON") from exc
        if not isinstance(value, dict):
            raise ApiError(400, "invalid_json",
                           "request body must be a JSON object")
        return value

    def _send_json(self, status: int, payload: Any,
                   headers: Optional[dict[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, method: str) -> None:
        try:
            self._handle(method)
        except ApiError as exc:
            error: dict[str, Any] = {"code": exc.code,
                                    "message": exc.message}
            error.update(exc.details)
            self._send_json(exc.status, {"error": error})
        except Exception:  # noqa: BLE001 - never leak internals to a client
            LOGGER.exception("account service request failed")
            self._send_json(500, {"error": {
                "code": "internal", "message": "internal error"}})

    def _authorized_account(self) -> sqlite3.Row:
        return self.app.store.authenticate(self._bearer())

    def _authorized_account_id(self, account_id: str) -> sqlite3.Row:
        account = self._authorized_account()
        if str(account["account_id"]) != str(account_id):
            raise ApiError(403, "forbidden_account",
                           "the identity token belongs to another account")
        return account

    def _handle(self, method: str) -> None:
        store = self.app.store
        split = urlsplit(self.path)
        path = split.path.rstrip("/") or "/"
        query = parse_qs(split.query)
        if path == "/healthz":
            if method != "GET":
                raise ApiError(405, "method_not_allowed", "GET only")
            self._send_json(200, {"ok": True})
            return
        if path == "/":
            if method != "GET":
                raise ApiError(405, "method_not_allowed", "GET only")
            self._send_json(200, {
                "service": "Arcade GDX account service",
                "contract": "/mkdx/v1",
                "card_format": CARD_FORMAT,
                "synthetic": True, "compatibility": "none"})
            return
        if not path.startswith("/mkdx/v1"):
            raise ApiError(404, "not_found", "unknown path")
        parts = [part for part in path[len("/mkdx/v1"):].strip("/").split("/")
                 if part]
        if not parts:
            if method != "GET":
                raise ApiError(405, "method_not_allowed", "GET only")
            self._send_json(200, {
                "service": "mkdx-account", "version": 1,
                "card_format": CARD_FORMAT, "synthetic": True,
                "compatibility": "none"})
            return
        head = parts[0]

        # -- accounts ---------------------------------------------------
        if head == "accounts":
            if len(parts) == 1:
                if method == "POST":
                    body = self._body() or {}
                    self._send_json(201, store.create_account(
                        str(body.get("display_name", "")),
                        str(body.get("pin", ""))))
                    return
                raise ApiError(405, "method_not_allowed", "POST only")
            account_id = parts[1]
            if len(parts) == 2:
                if method != "GET":
                    raise ApiError(405, "method_not_allowed", "GET only")
                self._send_json(200, store.account_payload(account_id))
                return
            tail = parts[2]
            if tail == "cards" and len(parts) == 3:
                if method != "POST":
                    raise ApiError(405, "method_not_allowed", "POST only")
                body = self._body() or {}
                self._send_json(201, store.bind_card(
                    account_id, str(body.get("card_uid", "")),
                    str(body.get("access_code", ""))))
                return
            if tail == "card-save" and len(parts) == 3:
                self._authorized_account_id(account_id)
                if method == "GET":
                    self._send_json(200, store.card_save_snapshot(account_id))
                    return
                if method == "POST":
                    self._send_json(200, store.save_card(
                        account_id, self._body() or {}))
                    return
                raise ApiError(405, "method_not_allowed", "GET or POST")
            raise ApiError(404, "not_found", "unknown account path")

        # -- identity ---------------------------------------------------
        if head == "identity":
            tail = parts[1] if len(parts) > 1 else ""
            if not tail:
                if method != "GET":
                    raise ApiError(405, "method_not_allowed", "GET only")
                account = self._authorized_account()
                self._send_json(200, store.identity_payload(
                    str(account["account_id"])))
                return
            if tail == "login" and len(parts) == 2:
                if method != "POST":
                    raise ApiError(405, "method_not_allowed", "POST only")
                body = self._body() or {}
                identifier = str(body.get("account_id")
                                 or body.get("display_name") or "")
                self._send_json(200, store.login(
                    identifier, str(body.get("pin", ""))))
                return
            if tail == "plates" and len(parts) == 2:
                if method != "GET":
                    raise ApiError(405, "method_not_allowed", "GET only")
                self._send_json(200, {
                    "family": identity.PLATE_FAMILY,
                    "plates": identity.plates(),
                    "synthetic": True, "compatibility": "none"})
                return
            if tail == "result" and len(parts) == 2:
                if method != "POST":
                    raise ApiError(405, "method_not_allowed", "POST only")
                account = self._authorized_account()
                body = self._body() or {}
                self._send_json(200, store.record_result(
                    str(account["account_id"]), body.get("position"),
                    str(body.get("course_id", ""))))
                return
            if tail == "card" and len(parts) == 2:
                if method != "GET":
                    raise ApiError(405, "method_not_allowed", "GET only")
                chip = str((query.get("chip_uid") or [""])[0])
                access = str((query.get("access_code") or [""])[0])
                row = store.card_for_chip(chip)
                if row is None:
                    raise ApiError(404, "card_not_bound",
                                   "card is not bound to an account")
                if access and str(row["access_code"]) != access:
                    raise ApiError(401, "access_code_mismatch",
                                   "access code does not match the bound card")
                self._send_json(200, store.identity_payload(
                    str(row["account_id"])))
                return
            if tail == "accounts" and len(parts) == 3:
                if method != "GET":
                    raise ApiError(405, "method_not_allowed", "GET only")
                self._send_json(200, store.identity_payload(parts[2]))
                return
            raise ApiError(404, "not_found", "unknown identity path")
        raise ApiError(404, "not_found", "unknown path")


# ---------------------------------------------------------------------------
# service
# ---------------------------------------------------------------------------

class AccountService:
    """HTTP account service around one :class:`AccountStore`."""

    def __init__(self, data_dir: Optional[str | Path] = None,
                 db_path: Optional[str | Path] = None,
                 host: str = "127.0.0.1", port: int = 8080,
                 token_ttl: int = TOKEN_TTL_SECONDS):
        if db_path is None:
            base = Path(data_dir) if data_dir is not None else Path(
                os.environ.get("ARCADEGDX_DATA") or ".")
            db_path = base / "account-service" / "account.db"
        self.store = AccountStore(db_path, token_ttl=token_ttl)
        self.host = str(host or "127.0.0.1")
        self.port = int(port)
        self.httpd: Optional[ThreadingHTTPServer] = None
        self.thread: Optional[threading.Thread] = None
        self.url = ""

    def start(self) -> str:
        self.httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self.httpd.app = self  # type: ignore[attr-defined]
        self.port = int(self.httpd.server_address[1])
        host = self.host
        if host in ("0.0.0.0", "::", ""):
            host = "127.0.0.1"
        self.url = "http://%s:%d" % (host, self.port)
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       name="agdx-account", daemon=True)
        self.thread.start()
        return self.url

    def stop(self) -> None:
        httpd, thread = self.httpd, self.thread
        self.httpd = self.thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)

    def serve_forever(self) -> None:
        if self.httpd is None:
            self.start()
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()


def serve(bind: str = "127.0.0.1", port: int = 8080,
          data_dir: Optional[str | Path] = None) -> int:
    """Run the account service until SIGINT/SIGTERM (``identity serve``)."""
    service = AccountService(data_dir=data_dir, host=bind, port=port)
    url = service.start()
    print(json.dumps({"ok": True, "url": url,
                      "db": str(service.store.db_path),
                      "card_format": CARD_FORMAT,
                      "synthetic": True, "compatibility": "none"},
                     separators=(",", ":")), flush=True)
    stop = threading.Event()

    def _signal(_signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _signal)
    signal.signal(signal.SIGTERM, _signal)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        service.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover - convenience only
    raise SystemExit(serve())
