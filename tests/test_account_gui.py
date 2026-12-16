#!/usr/bin/env python3
"""Offscreen Qt smoke tests for the account & sync settings tab (C3).

No network, game, Wine or GPU: the tab is built against a temporary INI/data
folder and its local status, persistence and conflict display are checked.
"""
import configparser
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from agdx import config as gui_config, identity as idmod  # noqa: E402
except Exception as exc:  # PySide6 is optional for the release CI unit step
    gui_config = None
    _IMPORT_ERROR = exc

ACCESS = "30764352518498791337"
CHIP = "7F5C9744F111111143262C3300040610"


def make_card(**over):
    card = {"name": "Cartao 1337", "access_code": ACCESS, "chip_id": CHIP,
            "created": 1700000000, "amid": 100001, "player_name": "MARIO"}
    card.update(over)
    return card


class FakeWin:
    """The bits of MainWindow the tab uses."""

    def __init__(self, cfg, ini, status):
        self.cfg = cfg
        self.ini = ini
        self.status = status

    def save(self):
        with open(self.ini, "w", encoding="utf-8") as handle:
            self.cfg.write(handle)


@unittest.skipIf(gui_config is None, "PySide6 not installed")
class AccountTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
            cls.app = QApplication.instance() or QApplication([])
        except Exception as exc:
            raise unittest.SkipTest(f"Qt unavailable: {exc}")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.ini = os.path.join(self.dir, "mkdxhook.ini")
        self.cards = os.path.join(self.dir, "cards")
        os.makedirs(self.cards)
        with open(self.ini, "w", encoding="utf-8") as handle:
            handle.write("[Card]\nAccessCode = %s\n[Account]\n"
                         "ServiceUrl = https://example.test:18443\n"
                         "CardSync = 0\n" % ACCESS)
        idmod.write_card(self.cards, make_card())
        self._old = (gui_config.INI, gui_config.CARDS, gui_config.paths.DATA)
        gui_config.INI = self.ini
        gui_config.CARDS = self.cards
        gui_config.paths.DATA = self.dir
        self.addCleanup(self._restore)
        for key in ("ARCADEGDX_ACCOUNT_SERVICE", "ARCADEGDX_ACCOUNT_CA"):
            old = os.environ.pop(key, None)
            if old is not None:
                self.addCleanup(os.environ.__setitem__, key, old)
        cfg = configparser.ConfigParser(interpolation=None, strict=False)
        cfg.optionxform = str
        cfg.read(self.ini, encoding="utf-8")
        for section in ("Card", "Account"):
            if not cfg.has_section(section):
                cfg.add_section(section)
        from PySide6.QtWidgets import QLabel
        self.win = FakeWin(cfg, self.ini, QLabel())

    def _restore(self):
        gui_config.INI, gui_config.CARDS, gui_config.paths.DATA = self._old

    def tab(self):
        return gui_config.AccountSyncTab(self.win)

    def test_tab_reflects_ini_and_never_shows_the_token(self):
        token = "secret-token-value"
        idmod.save_token_store(
            idmod.token_store_path(self.dir), service="https://example.test:18443",
            account_id="acct_x", token=token)
        save = idmod.resolve(idmod.load_card(self.cards, ACCESS))["card_save"]
        idmod.save_sync_state(idmod.sync_state_path(self.dir), {
            "schema": idmod.SYNC_SCHEMA,
            "cards": {ACCESS: {"account_id": "acct_x",
                               "service": "https://example.test:18443",
                               "revision": 3,
                               "save_sha256": save["current_save_sha256"],
                               "synced_at": 1000}}})
        tab = self.tab()
        self.assertEqual(tab.service.text(), "https://example.test:18443")
        self.assertFalse(tab.card_sync.isChecked())
        self.assertEqual(tab.force.checkState().value, 0)
        text = tab.status_label.text()
        self.assertIn(str(save["revision"]), text)
        self.assertIn("3", text)                     # last synced revision
        self.assertIn("acct_x", tab.account_state.text())
        from PySide6.QtWidgets import QLabel, QLineEdit
        shown = [w.text() for w in tab.findChildren(QLineEdit)]
        shown += [w.text() for w in tab.findChildren(QLabel)]
        self.assertFalse(any(token in value for value in shown))
        self.assertNotIn(token, json.dumps(self.win.cfg.__dict__, default=str))

    def test_save_settings_writes_only_account_keys(self):
        tab = self.tab()
        tab.service.setText("https://other.test:18443/")
        tab.card_sync.setChecked(True)
        tab.ca_file.setText("/tmp/ca.crt")
        tab.save_settings()
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
        cp.read(self.ini, encoding="utf-8")
        self.assertEqual(cp.get("Account", "ServiceUrl"), "https://other.test:18443")
        self.assertEqual(cp.get("Account", "CardSync"), "1")
        self.assertEqual(cp.get("Account", "CACert"), "/tmp/ca.crt")
        self.assertEqual(cp.get("Card", "AccessCode"), ACCESS)
        with open(self.ini, encoding="utf-8") as handle:
            self.assertNotIn("token", handle.read().lower())

    def test_conflict_and_push_results_update_the_status(self):
        tab = self.tab()
        errors, infos = [], []
        tab._error = lambda title, text: errors.append((title, text))
        tab._info = lambda title, text: infos.append(text)
        tab._on_finished(None, idmod.RemoteError(
            409, {"error": {"code": "card_save_conflict", "current_revision": 4}}))
        self.assertEqual(tab.remote, {"revision": 4})
        self.assertTrue(tab.remote_checked)
        self.assertIn("4", errors[0][1])
        self.assertIn("4", tab.status_label.text())
        tab._on_finished({"pushed": True, "revision": 5, "idempotent": False}, None)
        self.assertIn("5", infos[0])
        self.assertEqual(tab.remote, {"revision": 5})

    def test_new_ui_strings_have_english(self):
        from agdx import i18n
        old_pt, old_en = i18n._PT, i18n.EN
        misses = []

        class Recording(dict):
            def get(self, key, default=None):
                if key not in self:
                    misses.append(key)
                return super().get(key, default)

        i18n._PT = False
        i18n.EN = Recording(old_en)
        try:
            tab = self.tab()
            tab._info = tab._error = tab._confirm = lambda *a, **k: None
            for result in ({"remote": {"revision": 4}},
                           {"account": {"account_id": "a"}},
                           {"identity": {"account_id": "a"}},
                           {"pushed": True, "revision": 1},
                           {"pushed": True, "revision": 1, "idempotent": True},
                           {"pulled": True, "revision": 1},
                           {"pulled": False, "reason": "x"}):
                tab._handle_result(result)
            for error in (idmod.RemoteError(409, {"error": {"current_revision": 1}}),
                          idmod.RemoteError(401, {"error": "x"}),
                          idmod.RemoteError(404, {"error": "x"}),
                          idmod.RemoteError(0, {"error": "CERTIFICATE_VERIFY_FAILED"}),
                          idmod.IdentityError("x"), RuntimeError("x")):
                tab._handle_error(error)
        finally:
            i18n._PT, i18n.EN = old_pt, old_en
        self.assertEqual(misses, [])

    def test_pull_confirmation_warns_about_unsynced_changes(self):
        card = idmod.load_card(self.cards, ACCESS)
        idmod.ensure_identity(card)
        idmod.stamp_save(card)
        idmod.write_card(self.cards, card)
        idmod.save_token_store(
            idmod.token_store_path(self.dir), service="https://example.test:18443",
            account_id="acct_x", token="secret-token-value")
        idmod.save_sync_state(idmod.sync_state_path(self.dir), {
            "schema": idmod.SYNC_SCHEMA,
            "cards": {ACCESS: {"account_id": "acct_x",
                               "service": "https://example.test:18443",
                               "revision": 2, "save_sha256": "old"}}})
        tab = self.tab()
        texts = []
        tab._confirm = lambda title, text: texts.append(text) or False
        tab.pull()
        self.assertEqual(len(texts), 1)
        self.assertIn("backup", texts[0])
        self.assertTrue("Forçar" in texts[0] or "Force" in texts[0])
        self.assertFalse(tab.busy)


if __name__ == "__main__":
    unittest.main()
