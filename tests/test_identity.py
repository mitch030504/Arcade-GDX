#!/usr/bin/env python3
"""Host tests for local account identity / OnlineName / rank plate (C3/C4/E8).

Pure host tests: no game, Wine, GPU or network. The remote-service cases use
an injected fake opener against the /mkdx/v1 identity contract shapes.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import identity as idmod  # noqa: E402
from agdx import paths, world  # noqa: E402

ACCESS = "30764352518498791337"
CHIP = "7F5C9744F111111143262C3300040610"


def make_card(**over):
    card = {
        "name": "Cartao 1337",
        "access_code": ACCESS,
        "chip_id": CHIP,
        "created": 1700000000,
    }
    card.update(over)
    return card


def save_payload(name="MARIO", coins=0, classes=None, row_name=None):
    # Minimal saveData shape the fork server's converters tolerate.
    return [100001, "SHOP", 1700000000, "18.16",
            [row_name if row_name is not None else ACCESS,
             100001, 0, "SHOP", 0, name, coins] + [0] * 24 + ["JPN"],
            [classes or [], [], []], [], [], [], 0, "0" * 103, [], 0]


class ResolveTests(unittest.TestCase):
    def test_fallback_order_and_sources(self):
        card = make_card()
        r = idmod.resolve(card)
        self.assertEqual((r["online_name"], r["online_name_source"]),
                         ("Cartao 1337", "card"))
        card["player_name"] = "MARIO"
        r = idmod.resolve(card)
        self.assertEqual((r["online_name"], r["online_name_source"]),
                         ("MARIO", "player"))
        idmod.set_online_name(card, "LUIGI-1")
        r = idmod.resolve(card)
        self.assertEqual((r["online_name"], r["online_name_source"]),
                         ("LUIGI-1", "explicit"))
        # In-game rename does not overwrite an explicit OnlineName.
        card["player_name"] = "WARIO"
        r = idmod.resolve(card)
        self.assertEqual(r["online_name"], "LUIGI-1")
        self.assertEqual(r["player_name"], "WARIO")
        # Clearing falls back to the (new) in-game name again.
        idmod.set_online_name(card, "")
        self.assertEqual(idmod.resolve(card)["online_name"], "WARIO")
        # resolve() must not mutate a card that has no identity yet.
        plain = make_card()
        idmod.resolve(plain)
        self.assertNotIn("identity", plain)

    def test_default_name_when_nothing_set(self):
        card = make_card(name="")
        r = idmod.resolve(card)
        self.assertEqual((r["online_name"], r["online_name_source"]),
                         ("PLAYER", "default"))

    def test_online_name_validation(self):
        card = make_card()
        with self.assertRaises(idmod.IdentityError):
            idmod.set_online_name(card, "X" * 33)
        with self.assertRaises(idmod.IdentityError):
            idmod.set_online_name(card, "bad\nname")
        with self.assertRaises(idmod.IdentityError):
            idmod.set_online_name(card, 42)
        r = idmod.set_online_name(card, "  MARIO  ")
        self.assertEqual(r["online_name"], "MARIO")

    def test_rank_ladder_boundaries_and_plate(self):
        cases = [
            (0, "rookie", "plate-rookie"),
            (99, "rookie", "plate-rookie"),
            (100, "bronze", "plate-bronze"),
            (499, "bronze", "plate-bronze"),
            (500, "silver", "plate-silver"),
            (1499, "silver", "plate-silver"),
            (1500, "gold", "plate-gold"),
            (4000, "platinum", "plate-platinum"),
            (10000, "legend", "plate-legend"),
        ]
        for points, rank_id, plate_id in cases:
            card = make_card()
            idmod.ensure_identity(card)
            card["identity"]["bonus_points"] = points
            r = idmod.resolve(card)
            self.assertEqual(r["rank_points"], points, points)
            self.assertEqual(r["rank_id"], rank_id, points)
            self.assertEqual(r["plate_id"], plate_id, points)
            self.assertEqual(r["plate_family"], "independent-rank-plate")
            self.assertTrue(r["synthetic"])
            self.assertEqual(r["compatibility"], "none")
        self.assertEqual(idmod.next_rank(99), ("bronze", "Bronze", 100))
        self.assertIsNone(idmod.next_rank(10000))
        self.assertEqual(len(idmod.plates()), 6)

    def test_record_result_merit_and_validation(self):
        card = make_card(player_name="MARIO")
        r = idmod.record_result(card, 1)
        self.assertEqual((r["races"], r["wins"], r["bonus_points"]), (1, 1, 12))
        self.assertEqual(r["rank_points"], 25 + 50 + 12)
        r = idmod.record_result(card, 2)
        self.assertEqual((r["races"], r["wins"], r["bonus_points"]), (2, 1, 22))
        r = idmod.record_result(card, 8)
        self.assertEqual((r["races"], r["wins"], r["bonus_points"]), (3, 1, 22))
        for bad in (0, 9, -1, True, "1", 1.0):
            with self.assertRaises(idmod.IdentityError, msg=repr(bad)):
                idmod.record_result(make_card(), bad)

    def test_bind_captures_card_and_refuses_other_card(self):
        card = make_card(player_name="MARIO")
        r = idmod.bind_card(card, online_name="MARIO-ON")
        self.assertTrue(r["account_id"].startswith("acct_"))
        self.assertEqual(card["identity"]["bound_access_code"], ACCESS)
        self.assertEqual(card["identity"]["bound_chip_id"], CHIP)
        card["chip_id"] = "0" * 32
        with self.assertRaises(idmod.IdentityError):
            idmod.bind_card(card)

    def test_card_save_revision_and_idempotent_replay(self):
        card = make_card(player_name="MARIO")
        idmod.ensure_identity(card, now=1000)
        baseline = card["identity"]["card_save"]
        self.assertEqual(baseline["revision"], 0)
        self.assertEqual(baseline["save_sha256"], idmod.card_save_sha256(card))
        # Identical payload replay: no advance.
        self.assertFalse(idmod.stamp_save(card))
        self.assertEqual(card["identity"]["card_save"]["revision"], 0)
        # Changed progress: advance once.
        card["data"] = {"player_save": save_payload(coins=10),
                        "player_save_time": 111}
        self.assertTrue(idmod.stamp_save(card, now=2000))
        self.assertEqual(card["identity"]["card_save"]["revision"], 1)
        # Only the timestamp changed: still idempotent.
        card["data"]["player_save_time"] = 222
        self.assertFalse(idmod.stamp_save(card))
        self.assertEqual(card["identity"]["card_save"]["revision"], 1)
        # resolve exposes sync state against the current view.
        card["data"]["player_save"] = save_payload(coins=20)
        r = idmod.resolve(card)
        self.assertNotEqual(r["card_save"]["save_sha256"],
                            r["card_save"]["current_save_sha256"])


class GuestSurfaceTests(unittest.TestCase):
    """What the Banapass/profile path can carry back to the guest."""

    def test_name_override_is_only_an_explicit_online_name(self):
        card = make_card(player_name="MARIO")
        self.assertEqual(idmod.guest_name_override(card), "")
        idmod.set_online_name(card, "ONLINE-1")
        self.assertEqual(idmod.guest_name_override(card), "ONLINE-1")
        idmod.set_online_name(card, "")
        self.assertEqual(idmod.guest_name_override(card), "")
        # The index is the guest's own name slot in row32, not a new field.
        self.assertEqual(idmod.GUEST_NAME_INDEX, 0)

    def test_observe_guest_save_baselines_then_counts_class_deltas(self):
        card = make_card(player_name="MARIO")
        first = save_payload(classes=[[0, 3, 1, 2, 1]])
        self.assertEqual(idmod.observe_guest_save(card, None, first), {})
        second = save_payload(classes=[[0, 4, 2, 2, 2]])
        summary = idmod.observe_guest_save(card, first, second)
        self.assertEqual((summary["races"], summary["wins"],
                          summary["merit"]), (1, 1, 12))
        self.assertEqual(summary["classes"],
                         [{"class": 0, "races": 1, "wins": 1}])
        r = idmod.resolve(card)
        self.assertEqual((r["races"], r["wins"], r["bonus_points"]), (1, 1, 12))
        # Identical replay of the same save counts nothing.
        self.assertEqual(idmod.observe_guest_save(card, second, second), {})
        self.assertEqual(idmod.resolve(card)["races"], 1)
        # The audit ledger keeps the accepted observation.
        self.assertEqual(len(card["identity"]["guest_results"]), 1)

    def test_observe_guest_save_rejects_implausible_records(self):
        card = make_card(player_name="MARIO")
        old = save_payload(classes=[[0, 3, 1, 2, 1]])
        # wins > races is impossible for a class record.
        self.assertEqual(
            idmod.observe_guest_save(card, old,
                                     save_payload(classes=[[0, 4, 5, 2, 0]])), {})
        # A decreasing counter is a reset, not a result.
        self.assertEqual(
            idmod.observe_guest_save(card, old,
                                     save_payload(classes=[[0, 2, 0, 2, 1]])), {})
        # A class with no previous record is a baseline, not a delta.
        self.assertEqual(
            idmod.observe_guest_save(card, old,
                                     save_payload(classes=[[1, 9, 9, 0, 9]])), {})
        # Malformed entries are ignored; a valid one in the same save counts.
        mixed = save_payload(classes=[["x", 1, 1, 1, 1], [0, 4, 1, 2, 1],
                                      [0, 9, 9, 9, 9]])
        summary = idmod.observe_guest_save(card, old, mixed)
        self.assertEqual((summary["races"], summary["wins"],
                          summary["merit"]), (1, 0, 0))

    def test_observe_guest_save_counts_multiple_classes_and_clears_remote(self):
        card = make_card(player_name="MARIO")
        idmod.ensure_identity(card)
        card["identity"]["remote_rank_points"] = 900
        old = save_payload(classes=[[0, 1, 0, 0, 0], [2, 5, 2, 1, 1]])
        new = save_payload(classes=[[0, 2, 0, 0, 0], [2, 7, 4, 1, 2]])
        summary = idmod.observe_guest_save(card, old, new)
        self.assertEqual((summary["races"], summary["wins"],
                          summary["merit"]), (3, 2, 24))
        self.assertNotIn("remote_rank_points", card["identity"])
        self.assertEqual(summary["rank_points"], 25 * 3 + 50 * 2 + 24)


class GuestCoinTests(unittest.TestCase):
    """The displayed wallet slot: row31[25] -> row32[27] -> [player+0xE4]."""

    def _save(self, slot25=72, slot24=22):
        save = save_payload()
        save[4][24] = slot24
        save[4][25] = slot25
        return save

    def test_save_coin_slot_is_the_displayed_wallet(self):
        self.assertEqual(idmod.GUEST_COIN_SAVE_INDEX, 25)
        self.assertEqual(idmod.GUEST_COIN_INDEX, 27)
        self.assertEqual(idmod.guest_save_coins(self._save()), 72)
        # row32[26] (save[24]) is the other half of the pair, not the
        # displayed wallet: changing it alone changes nothing.
        self.assertEqual(idmod.guest_save_coins(self._save(slot24=999)), 72)

    def test_save_coin_slot_rejects_malformed_values(self):
        for bad in ("72", True, -1, idmod.MAX_COINS + 1, None):
            save = self._save()
            save[4][25] = bad
            self.assertIsNone(idmod.guest_save_coins(save), bad)
        self.assertIsNone(idmod.guest_save_coins(None))
        self.assertIsNone(idmod.guest_save_coins([0, 0, 0, 0]))
        self.assertIsNone(idmod.guest_save_coins([0, 0, 0, 0, [0] * 25]))
        self.assertEqual(idmod.guest_save_coins(self._save(slot25=idmod.MAX_COINS)),
                         idmod.MAX_COINS)

    def test_observe_guest_coins_stores_the_wallet(self):
        card = make_card(player_name="MARIO")
        self.assertEqual(idmod.observe_guest_coins(card, self._save()), 72)
        r = idmod.resolve(card)
        self.assertEqual((r["coins"], r["guest_coins"], r["coins_override"]),
                         (72, 72, None))
        # Replay is idempotent.
        self.assertEqual(idmod.observe_guest_coins(card, self._save()), 72)
        self.assertEqual(idmod.resolve(card)["coins"], 72)
        # A malformed save never erases the stored wallet.
        self.assertEqual(idmod.observe_guest_coins(card, [0, 0, 0, 0, [0] * 25]), None)
        self.assertEqual(idmod.resolve(card)["coins"], 72)

    def test_explicit_coins_override_wins_and_can_be_cleared(self):
        card = make_card(player_name="MARIO")
        idmod.observe_guest_coins(card, self._save(slot25=72))
        self.assertIsNone(idmod.guest_coin_override(card))
        r = idmod.set_coins(card, 500)
        self.assertEqual((r["coins"], r["guest_coins"], r["coins_override"],
                          r["coins_source"]), (500, 72, 500, "override"))
        self.assertEqual(idmod.guest_coin_override(card), 500)
        # A later guest save updates the extracted wallet but not the override.
        idmod.observe_guest_coins(card, self._save(slot25=99))
        r = idmod.resolve(card)
        self.assertEqual((r["coins"], r["guest_coins"], r["coins_override"]),
                         (500, 99, 500))
        # Rank points use what the guest would see (the override).
        self.assertEqual(r["points_breakdown"]["coins"], 500)
        r = idmod.set_coins(card, None)
        self.assertEqual((r["coins"], r["coins_override"], r["coins_source"]),
                         (99, None, "card"))
        self.assertIsNone(idmod.guest_coin_override(card))

    def test_set_coins_validation(self):
        card = make_card()
        for bad in (-1, idmod.MAX_COINS + 1, True, "5", 1.5):
            with self.assertRaises(idmod.IdentityError):
                idmod.set_coins(card, bad)
        self.assertEqual(idmod.set_coins(card, 0)["coins"], 0)
        self.assertEqual(idmod.set_coins(card, idmod.MAX_COINS)["coins"],
                         idmod.MAX_COINS)


class LocalStoreTests(unittest.TestCase):
    def test_identity_travels_with_exported_card_file(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            cards_a = os.path.join(a, "cards")
            card = make_card(player_name="MARIO")
            idmod.bind_card(card, online_name="MARIO-ON")
            idmod.record_result(card, 1)
            card["data"] = {"player_save": save_payload()}
            idmod.stamp_save(card)
            path = idmod.write_card(cards_a, card)
            # Simulate export on A -> import on B (plain file copy).
            with open(path, encoding="utf-8") as fh:
                exported = fh.read()
            os.makedirs(os.path.join(b, "cards"))
            with open(os.path.join(b, "cards", f"{ACCESS}.json"), "w",
                      encoding="utf-8") as fh:
                fh.write(exported)
            loaded = idmod.load_card(os.path.join(b, "cards"), ACCESS)
            r = idmod.resolve(loaded)
            self.assertEqual(r["online_name"], "MARIO-ON")
            self.assertEqual(r["rank_points"], 87)
            self.assertEqual(r["card_save"]["revision"], 1)
            self.assertEqual(r["card_save"]["save_sha256"],
                             r["card_save"]["current_save_sha256"])

    def test_online_name_for_access_and_missing_card(self):
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            card = make_card(player_name="MARIO")
            idmod.set_online_name(card, "ONLINE-1")
            idmod.write_card(cards, card)
            self.assertEqual(idmod.online_name_for_access(ACCESS, cards),
                             "ONLINE-1")
            self.assertEqual(idmod.online_name_for_access("9" * 20, cards), "")
            self.assertEqual(idmod.online_name_for_access("", cards), "")

    def test_world_display_name_prefers_online_name(self):
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            card = make_card(player_name="MARIO", name="CARDLABEL")
            idmod.set_online_name(card, "ONLINE-2")
            idmod.write_card(cards, card)
            ini = os.path.join(d, "mkdxhook.ini")
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write(f"[Card]\nAccessCode = {ACCESS}\nName = CARDLABEL\n")
            old = paths.CARDS
            paths.CARDS = cards
            try:
                cfg = world.read_config(ini)
            finally:
                paths.CARDS = old
            self.assertEqual(cfg.display_name, "ONLINE-2")
            # Explicit WorldName still wins over OnlineName.
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write("[Network]\nWorldName = EXPLICIT\n"
                         f"[Card]\nAccessCode = {ACCESS}\n")
            paths.CARDS = cards
            try:
                cfg = world.read_config(ini)
            finally:
                paths.CARDS = old
            self.assertEqual(cfg.display_name, "EXPLICIT")


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class RemoteClientTests(unittest.TestCase):
    def _client(self, handler, token=""):
        seen = {}

        def opener(req, timeout=0):
            seen["url"] = req.full_url
            seen["method"] = req.get_method()
            seen["auth"] = req.get_header("Authorization")
            seen["body"] = json.loads(req.data.decode("utf-8")) if req.data else None
            reply = handler(req.full_url, seen["body"])
            if isinstance(reply, tuple):   # (status, payload) error shape
                body = json.dumps(reply[1]).encode("utf-8")
                raise urllib.error.HTTPError(
                    req.full_url, reply[0], "err", {}, io.BytesIO(body))
            return _FakeResponse(reply)

        return idmod.RemoteClient("http://127.0.0.1:8080", token=token,
                                  opener=opener), seen

    def test_login_stamps_card_and_stores_token_outside_card(self):
        identity = {
            "account_id": "acct_remote1", "amid": 2010001,
            "name": "MARIO", "display_name": "MARIO-ON",
            "rank_id": "silver", "rank_name": "Silver", "rank_points": 783,
            "next_rank_id": "gold", "next_rank_points": 1500,
            "races": 9, "wins": 5, "plate_id": "plate-silver",
            "plate_label": "RANK PLATE - SILVER", "plate_accent": "#b9c2cc",
            "plate_family": "independent-rank-plate", "card_uid": CHIP,
            "synthetic": True, "compatibility": "none",
        }

        def handler(url, body):
            if url.endswith("/mkdx/v1/identity/login"):
                self.assertEqual(body, {"account_id": "MARIO-ON", "pin": "1234"})
                return {"token": "sekrit-token", "expires_at": 9999999999,
                        "identity": identity, "synthetic": True,
                        "compatibility": "none"}
            raise AssertionError(url)

        client, seen = self._client(handler)
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            card = make_card(player_name="MARIO")
            store = idmod.token_store_path(d)
            out = idmod._login_and_stamp(client, "MARIO-ON", "1234",
                                         card, cards, store)
            self.assertEqual(out["card_identity"]["account_id"], "acct_remote1")
            self.assertEqual(out["card_identity"]["online_name"], "MARIO-ON")
            self.assertEqual(out["card_identity"]["rank_points"], 783)
            self.assertEqual(out["card_identity"]["rank_points_source"], "remote")
            self.assertEqual(out["card_identity"]["rank_id"], "silver")
            # Fork AMID is never overwritten by the remote one.
            self.assertEqual(out["card_identity"]["amid"], 0)
            self.assertEqual(out["card_identity"]["remote_amid"], 2010001)
            # Token lives only in the 0600 token store, never in the card.
            self.assertEqual(oct(os.stat(store).st_mode & 0o777), "0o600")
            stored = idmod.load_token_store(store)
            self.assertEqual(stored["token"], "sekrit-token")
            with open(os.path.join(cards, f"{ACCESS}.json"),
                      encoding="utf-8") as fh:
                self.assertNotIn("sekrit-token", fh.read())
            self.assertNotIn("token", card["identity"])

    def test_remote_card_identity_and_error_mapping(self):
        def handler(url, body):
            if "chip_uid=" in url:
                return {"account_id": "acct_r", "online_name": "X"}
            return (401, {"error": {"code": "invalid_credentials"}})

        client, seen = self._client(handler)
        got = client.card_identity(CHIP, ACCESS)
        self.assertEqual(got["account_id"], "acct_r")
        self.assertIn("access_code=" + ACCESS, seen["url"])
        with self.assertRaises(idmod.RemoteError) as cm:
            client.login("nobody", "bad")
        self.assertEqual(cm.exception.status, 401)

    def test_no_service_configured_is_remote_error(self):
        with self.assertRaises(idmod.RemoteError):
            idmod.RemoteClient("")


class ServerStampTests(unittest.TestCase):
    """The fork local server creates/stamps identity on the guest flows."""

    def setUp(self):
        from agdx import server
        self.server = server
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cards = os.path.join(self._tmp.name, "cards")
        os.makedirs(self.cards)
        self._old = (server.CARDS, server.LOG, dict(server.STATE))
        server.CARDS = self.cards
        server.LOG = os.path.join(self._tmp.name, "server.log")
        server.STATE.clear()
        server.STATE["card"] = ACCESS
        self.addCleanup(self._restore)

    def _restore(self):
        self.server.CARDS, self.server.LOG, state = self._old
        self.server.STATE.clear()
        self.server.STATE.update(state)

    def _card_file(self):
        with open(os.path.join(self.cards, f"{ACCESS}.json"),
                  encoding="utf-8") as fh:
            return json.load(fh)

    def test_save_player_creates_identity_and_save_data_stamps_revision(self):
        server = self.server
        idmod.write_card(self.cards, make_card())
        req = [0] * 6 + ["MARIO"]
        resp = server.h_save_player("/amid/savePlayer", req)
        self.assertEqual(resp[0], 0)
        doc = self._card_file()
        self.assertEqual(doc["player_name"], "MARIO")
        self.assertTrue(doc["identity"]["account_id"].startswith("acct_"))
        self.assertEqual(doc["identity"]["card_save"]["revision"], 0)

        server.h_store("player_save")("/player/saveData", save_payload(coins=10))
        doc = self._card_file()
        self.assertEqual(doc["identity"]["card_save"]["revision"], 1)
        # Identical replay through the server: no advance.
        server.h_store("player_save")("/player/saveData", save_payload(coins=10))
        doc = self._card_file()
        self.assertEqual(doc["identity"]["card_save"]["revision"], 1)
        # Acting on an explicit OnlineName survives later guest saves.
        idmod.set_online_name(doc, "KEEP-ME")
        idmod.write_card(self.cards, doc)
        server.h_store("player_save")("/player/saveData", save_payload(coins=30))
        doc = self._card_file()
        self.assertEqual(doc["identity"]["online_name"], "KEEP-ME")
        self.assertEqual(doc["identity"]["card_save"]["revision"], 2)

    def test_player_get_serves_explicit_online_name_in_guest_name_slot(self):
        server = self.server
        card = make_card(player_name="MARIO")
        card["data"] = {"player_save": save_payload(row_name="MARIO")}
        idmod.write_card(self.cards, card)
        reply = server.h_player_get("/player/getData", [])
        self.assertEqual(reply[0], 0)
        self.assertEqual(reply[1][0], "MARIO")
        # An explicit OnlineName replaces the guest's own name slot only in
        # the reply: the saved card keeps the in-game name.
        doc = self._card_file()
        idmod.set_online_name(doc, "ONLINE-1")
        idmod.write_card(self.cards, doc)
        reply = server.h_player_get("/player/getData", [])
        self.assertEqual(reply[1][0], "ONLINE-1")
        self.assertEqual(self._card_file()["player_name"], "MARIO")

    def test_player_get_serves_explicit_coins_in_displayed_slot(self):
        server = self.server
        save = save_payload(row_name="MARIO")
        save[4][24], save[4][25] = 22, 72      # row32[26] / row32[27]
        card = make_card(player_name="MARIO")
        card["data"] = {"player_save": save}
        idmod.write_card(self.cards, card)
        reply = server.h_player_get("/player/getData", [])
        self.assertEqual(reply[0], 0)
        # Without an explicit value the guest's own wallet is untouched.
        self.assertEqual((reply[1][26], reply[1][27]), (22, 72))
        doc = self._card_file()
        idmod.set_coins(doc, 555)
        idmod.write_card(self.cards, doc)
        reply = server.h_player_get("/player/getData", [])
        self.assertEqual((reply[1][26], reply[1][27]), (22, 555))
        # Only the reply is overridden; the saved card keeps the guest wallet.
        self.assertEqual(self._card_file()["data"]["player_save"][4][25], 72)

    def test_save_data_extracts_the_displayed_wallet(self):
        server = self.server
        card = make_card(player_name="MARIO")
        idmod.write_card(self.cards, card)
        save = save_payload()
        save[4][24], save[4][25] = 22, 72
        server.h_store("player_save")("/player/saveData", save)
        doc = self._card_file()
        self.assertEqual(doc["identity"]["coins"], 72)
        self.assertEqual(idmod.resolve(doc)["rank_points"], 72)

    def test_save_data_advances_identity_from_guest_result_counters(self):
        server = self.server
        card = make_card(player_name="MARIO")
        card["data"] = {"player_save": save_payload(classes=[[0, 1, 0, 0, 0]])}
        idmod.write_card(self.cards, card)
        # The guest's next credit-end save: one race, one win in class 0.
        server.h_store("player_save")(
            "/player/saveData",
            save_payload(classes=[[0, 2, 1, 0, 1]]))
        doc = self._card_file()
        self.assertEqual((doc["identity"]["races"],
                          doc["identity"]["wins"],
                          doc["identity"]["bonus_points"]), (1, 1, 12))
        # Replaying the same save does not double-count.
        server.h_store("player_save")(
            "/player/saveData",
            save_payload(classes=[[0, 2, 1, 0, 1]]))
        doc = self._card_file()
        self.assertEqual(doc["identity"]["races"], 1)
        self.assertEqual(doc["identity"]["wins"], 1)


class CliTests(unittest.TestCase):
    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = idmod.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_cli_bind_show_result_and_card_save(self):
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            idmod.write_card(cards, make_card(player_name="MARIO"))
            base = ["--data-dir", d]
            rc, out, err = self._run(base + ["bind", "--access", ACCESS,
                                             "--online-name", "CLI-ON"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["online_name"], "CLI-ON")
            rc, out, err = self._run(base + ["result", "--access", ACCESS,
                                             "--position", "1"])
            self.assertEqual(rc, 0, err)
            r = json.loads(out)
            self.assertEqual((r["races"], r["wins"], r["rank_points"]), (1, 1, 87))
            rc, out, err = self._run(base + ["card-save", "--access", ACCESS])
            self.assertEqual(rc, 0, err)
            self.assertTrue(json.loads(out)["in_sync"])
            rc, out, err = self._run(base + ["plates"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["family"], "independent-rank-plate")
            # Validation error: exit 4, nothing on stdout JSON success path.
            rc, out, err = self._run(base + ["set-online-name", "--access", ACCESS,
                                             "--name", "X" * 40])
            self.assertEqual(rc, 4)
            self.assertIn("local", err)
            # Coins: an explicit value is served to the guest; empty clears it.
            rc, out, err = self._run(base + ["set-coins", "--access", ACCESS,
                                             "--coins", "1234"])
            self.assertEqual(rc, 0, err)
            r = json.loads(out)
            self.assertEqual((r["coins"], r["coins_override"]), (1234, 1234))
            rc, out, err = self._run(base + ["set-coins", "--access", ACCESS,
                                             "--coins", ""])
            self.assertEqual(rc, 0, err)
            r = json.loads(out)
            self.assertIsNone(r["coins_override"])
            rc, out, err = self._run(base + ["set-coins", "--access", ACCESS,
                                             "--coins", "-3"])
            self.assertEqual(rc, 4)
            self.assertIn("local", err)

    def test_run_py_identity_dispatch_smoke(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            idmod.write_card(cards, make_card(player_name="MARIO"))
            proc = subprocess.run(
                [sys.executable, os.path.join(ROOT, "run.py"), "identity",
                 "--data-dir", d, "show", "--access", ACCESS],
                capture_output=True, text=True, timeout=60, cwd=ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["online_name"], "MARIO")


if __name__ == "__main__":
    unittest.main()
