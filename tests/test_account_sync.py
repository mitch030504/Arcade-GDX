#!/usr/bin/env python3
"""Integration tests: fork JSON card save across two simulated hosts (C3).

A real local ``/mkdx/v1`` account service (``agdx/account_service.py``) runs
on 127.0.0.1 in these tests: host A pushes its card, host B pulls it, and the
local Banapass server on B answers the guest's ``/player/getData`` from the
restored card JSON.  No game, Wine, GPU or external network is used.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import account_service, identity as idmod, play, server  # noqa: E402

ACCESS = "30764352518498791337"
CHIP = "7F5C9744F111111143262C3300040610"
PIN = "1234"


def save_payload(name="MARIO", coins=0):
    # The minimal /player/saveData shape the fork server's converters accept.
    return [100001, "SHOP", 1700000000, "18.16",
            [ACCESS, 100001, 0, "SHOP", 0, name, coins] + [0] * 24 + ["JPN"],
            [[], [], []], [], [], [], 0, "0" * 103, [], 0]


def make_card(**over):
    card = {
        "name": "Cartao 1337",
        "access_code": ACCESS,
        "chip_id": CHIP,
        "created": 1700000000,
        "amid": 100001,
        "registered": True,
        "player_name": "MARIO",
        "data": {"player_save": save_payload(coins=10), "player_save_time": 111},
    }
    card.update(over)
    return card


def guest_get_data(cards_dir, access):
    """The guest-visible /player/getData reply served from a cards folder."""
    old_cards, old_log, old_state = server.CARDS, server.LOG, dict(server.STATE)
    server.CARDS = cards_dir
    server.LOG = os.path.join(os.path.dirname(cards_dir), "server-test.log")
    server.STATE.clear()
    server.STATE["card"] = access
    try:
        return server.h_player_get("/player/getData", [])
    finally:
        server.CARDS, server.LOG = old_cards, old_log
        server.STATE.clear()
        server.STATE.update(old_state)


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data = self._tmp.name
        self.service = account_service.AccountService(
            data_dir=self.data, host="127.0.0.1", port=0)
        self.url = self.service.start()
        self.addCleanup(self.service.stop)

    def host(self, name):
        return os.path.join(self.data, name)

    def login(self, name="MARIO", pin=PIN, display=None):
        client = idmod.RemoteClient(self.url)
        created = client.create_account(display or name, pin)
        reply = client.login(created["account_id"], pin)
        return created, reply

    def remember(self, data_dir, account_id, token):
        idmod.save_token_store(
            idmod.token_store_path(data_dir), service=self.url,
            account_id=account_id, token=token)

    def push(self, cards_dir, data_dir, token, expected=None):
        return idmod.sync_push(
            cards_dir, ACCESS, self.url, token, expected_revision=expected,
            data_dir=data_dir)

    def pull(self, cards_dir, data_dir, token, force=False):
        return idmod.sync_pull(
            cards_dir, self.url, token, force=force, data_dir=data_dir)


class TwoHostTests(ServiceTestCase):
    def test_save_on_a_fetch_on_b_restores_guest_progress(self):
        created, login_a = self.login()
        account = created["account_id"]
        token_a = login_a["token"]
        token_b = idmod.RemoteClient(self.url).login(account, PIN)["token"]
        cards_a, cards_b = self.host("a/cards"), self.host("b/cards")
        data_a, data_b = self.host("a"), self.host("b")
        self.remember(data_a, account, token_a)
        self.remember(data_b, account, token_b)

        card_a = make_card()
        idmod.ensure_identity(card_a, now=1000)
        idmod.stamp_save(card_a, now=1000)
        idmod.write_card(cards_a, card_a)

        pushed = self.push(cards_a, data_a, token_a)
        self.assertTrue(pushed["pushed"])
        self.assertEqual(pushed["revision"], 1)
        self.assertFalse(pushed["idempotent"])

        pulled = self.pull(cards_b, data_b, token_b)
        self.assertTrue(pulled["pulled"])
        self.assertEqual(pulled["revision"], 1)

        card_a = idmod.load_card(cards_a, ACCESS)
        card_b = idmod.load_card(cards_b, ACCESS)
        strip = lambda c: {k: v for k, v in c.items() if k != "_file"}  # noqa: E731
        self.assertEqual(strip(card_a), strip(card_b))
        self.assertEqual(card_b["data"]["player_save"],
                         save_payload(coins=10))

        # Guest-visible progress: the local Banapass server on B answers the
        # guest's /player/getData exactly like host A.
        reply_a = guest_get_data(cards_a, ACCESS)
        reply_b = guest_get_data(cards_b, ACCESS)
        self.assertEqual(reply_a, reply_b)
        self.assertEqual(reply_b[0], 0)
        self.assertEqual(reply_b[1][0], ACCESS)         # access code
        self.assertEqual(reply_b[1][1], 100001)         # AMID
        self.assertEqual(reply_b[1][7], "MARIO")        # player name
        self.assertEqual(reply_b[5], "0" * 103)         # unlock bits

        # A second pull is a no-op: nothing changed.
        again = self.pull(cards_b, data_b, token_b)
        self.assertFalse(again["pulled"])
        self.assertEqual(again["reason"], "already up to date")

    def test_conflict_idempotent_replay_and_backup(self):
        created, login = self.login()
        account, token = created["account_id"], login["token"]
        cards, data = self.host("a/cards"), self.host("a")
        self.remember(data, account, token)
        idmod.write_card(cards, make_card())
        self.assertEqual(self.push(cards, data, token)["revision"], 1)

        card = idmod.load_card(cards, ACCESS)
        card["data"]["player_save"] = save_payload(coins=20)
        idmod.write_card(cards, card)

        with self.assertRaises(idmod.RemoteError) as caught:
            self.push(cards, data, token, expected=0)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(
            caught.exception.payload["error"]["current_revision"], 1)

        # Changed progress with the current revision is accepted once.
        self.assertEqual(self.push(cards, data, token, expected=1)["revision"],
                         2)
        # Replaying the stored card with a stale revision is idempotent.
        replay = self.push(cards, data, token, expected=0)
        self.assertTrue(replay["idempotent"])
        self.assertEqual(replay["revision"], 2)

        remote = idmod.RemoteClient(self.url, token=token).card_save(account)
        self.assertEqual(remote["backups"], [1])
        self.assertEqual(remote["revision"], 2)

    def test_token_is_account_scoped(self):
        created, login = self.login("MARIO")
        account, token = created["account_id"], login["token"]
        _other, other_login = self.login("LUIGI")
        cards, data = self.host("a/cards"), self.host("a")
        self.remember(data, account, token)
        idmod.write_card(cards, make_card())
        self.push(cards, data, token)

        for bad_token, status in ((other_login["token"], 403),
                                  ("", 401), ("not-a-token", 401)):
            client = idmod.RemoteClient(self.url, token=bad_token)
            with self.assertRaises(idmod.RemoteError) as caught:
                client.card_save(account)
            self.assertEqual(caught.exception.status, status)

    def test_restart_keeps_card_and_tokens(self):
        created, login = self.login()
        account, token = created["account_id"], login["token"]
        cards, data = self.host("a/cards"), self.host("a")
        self.remember(data, account, token)
        idmod.write_card(cards, make_card())
        self.push(cards, data, token)

        self.service.stop()
        self.service = account_service.AccountService(
            data_dir=self.data, host="127.0.0.1", port=0)
        self.addCleanup(self.service.stop)
        self.url = self.service.start()
        remote = idmod.RemoteClient(self.url, token=token).card_save(account)
        self.assertEqual(remote["revision"], 1)
        self.assertEqual(remote["card"]["access_code"], ACCESS)


class PullSafetyTests(ServiceTestCase):
    def _remote_card(self):
        created, login = self.login()
        account, token = created["account_id"], login["token"]
        cards_a, data_a = self.host("a/cards"), self.host("a")
        self.remember(data_a, account, token)
        idmod.write_card(cards_a, make_card())
        self.push(cards_a, data_a, token)
        token_b = idmod.RemoteClient(self.url).login(account, PIN)["token"]
        data_b = self.host("b")
        self.remember(data_b, account, token_b)
        return cards_a, data_b, token_b

    def test_unsynced_local_card_is_preserved_until_forced(self):
        cards_a, data_b, token_b = self._remote_card()
        cards_b = self.host("b/cards")
        local = make_card(data={"player_save": save_payload(coins=99),
                                "player_save_time": 222})
        idmod.write_card(cards_b, local)

        with self.assertRaises(idmod.IdentityError):
            self.pull(cards_b, data_b, token_b)
        self.assertEqual(idmod.load_card(cards_b, ACCESS)["data"]
                         ["player_save"], save_payload(coins=99))

        result = self.pull(cards_b, data_b, token_b, force=True)
        self.assertTrue(result["pulled"])
        self.assertTrue(os.path.isfile(result["backup"]))
        with open(result["backup"], encoding="utf-8") as handle:
            backup = json.load(handle)
        self.assertEqual(backup["data"]["player_save"],
                         save_payload(coins=99))
        restored = idmod.load_card(cards_b, ACCESS)
        self.assertEqual(restored["data"]["player_save"],
                         save_payload(coins=10))
        self.assertEqual(restored["identity"]["card_save"]["revision"],
                         idmod.load_card(cards_a, ACCESS)
                         ["identity"]["card_save"]["revision"])

    def test_other_chip_is_refused_without_force(self):
        _cards_a, data_b, token_b = self._remote_card()
        cards_b = self.host("b/cards")
        idmod.write_card(cards_b, make_card(chip_id="AB" * 16))
        with self.assertRaises(idmod.IdentityError):
            self.pull(cards_b, data_b, token_b)
        self.assertEqual(idmod.load_card(cards_b, ACCESS)["chip_id"],
                         "AB" * 16)
        self.assertTrue(self.pull(cards_b, data_b, token_b, force=True)
                        ["pulled"])
        self.assertEqual(idmod.load_card(cards_b, ACCESS)["chip_id"], CHIP)


class OptInTests(ServiceTestCase):
    def test_card_sync_is_opt_in_and_off_means_no_network(self):
        with tempfile.TemporaryDirectory() as folder:
            ini = os.path.join(folder, "mkdxhook.ini")

            def write(text):
                with open(ini, "w", encoding="utf-8") as handle:
                    handle.write(text)

            write("[Account]\nServiceUrl = http://127.0.0.1:9\n")
            self.assertFalse(idmod.card_sync_enabled(ini))
            # A stored token does not matter while the opt-in is off.
            idmod.save_token_store(
                idmod.token_store_path(folder),
                service="http://127.0.0.1:9", account_id="acct_x",
                token="never-used")
            self.assertEqual(
                idmod.auto_sync_pull(ini_path=ini, cards_dir=os.path.join(
                    folder, "cards"), data_dir=folder), {"enabled": False})
            self.assertEqual(
                idmod.auto_sync_push(ini_path=ini, cards_dir=os.path.join(
                    folder, "cards"), data_dir=folder), {"enabled": False})

            write("[Account]\nServiceUrl = http://127.0.0.1:9\nCardSync = 1\n")
            self.assertTrue(idmod.card_sync_enabled(ini))
            with tempfile.TemporaryDirectory() as fresh:
                pulled = idmod.auto_sync_pull(
                    ini_path=ini, cards_dir=os.path.join(fresh, "cards"),
                    data_dir=fresh)
                self.assertTrue(pulled["enabled"])
                self.assertIn("token", pulled["reason"])
            write("[Account]\nCardSync = yes\n")
            self.assertTrue(idmod.card_sync_enabled(ini))
            write("[Account]\nCardSync = 0\n")
            self.assertFalse(idmod.card_sync_enabled(ini))

    def test_play_hooks_never_raise(self):
        old_pull, old_push = idmod.auto_sync_pull, idmod.auto_sync_push
        calls = []
        try:
            def boom(*_a, **_k):
                calls.append("pull")
                raise RuntimeError("service down")

            idmod.auto_sync_pull = boom
            idmod.auto_sync_push = lambda *a, **k: (
                calls.append("push") or {"enabled": True, "pushed": True,
                                         "access_code": ACCESS, "revision": 3})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                play._card_sync("pull")
                play._card_sync("push")
            self.assertEqual(calls, ["pull", "push"])
            text = out.getvalue()
            self.assertIn("skipped", text)
            self.assertIn("revision 3", text)
        finally:
            idmod.auto_sync_pull, idmod.auto_sync_push = old_pull, old_push


if __name__ == "__main__":
    unittest.main()
