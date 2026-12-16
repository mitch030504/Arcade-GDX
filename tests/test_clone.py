#!/usr/bin/env python3
"""Host tests for clone battles (agdx.clone, E7; main-project E8 port).

No game, Wine or GPU is needed.  Covers the file-backed mkdx-clone/1 store,
the guest /avatar/getData element mapping (24 fields, decoded in the main
project from the guest parser 0x705870 / materialiser 0x7602F0), the
[mKDXHook] clone config, the fork server handler, the CLI and a GUI smoke
test.  The live sel=34 clone challenge race is explicitly not claimed here.
"""
import configparser
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import clone  # noqa: E402
from agdx import paths  # noqa: E402
from agdx import server  # noqa: E402

ACCESS_A = "30764352518498791337"
ACCESS_B = "30764352518498791338"
ACCESS_C = "30764352518498791339"
ACCESS_D = "30764352518498791340"


def clone_body(name="MARIO", speed=0.98, drift=0.76, lap=45_000):
    return {
        "identity": {
            "name": name, "rank_id": "silver", "rank_name": "Silver",
            "plate_id": "plate-silver", "plate_label": "RANK PLATE - SILVER",
            "chara": 3, "chara_type": 1, "kart": 7, "kart_color": 2,
            "avatar_id": 4, "namcam_frame": 5, "place_id": "JPN00123",
            "prefecture_id": 13, "honor_type_id": 1, "honor_id": 2,
        },
        "loadout": {"items": [{"id": 1, "level": 2}, {"id": 14, "level": 1},
                              {"id": 5, "level": 3}]},
        "style": {"speed_rate": speed, "drift_rate": drift,
                  "start_dash": 0.5, "intelligence": 2},
        "trace": {
            "course_id": "mkdx_course", "mode": 1,
            "inputs": [
                {"t_ms": 0, "throttle": 255, "brake": 0, "steer": 0, "buttons": 0},
                {"t_ms": 500, "throttle": 255, "brake": 0, "steer": -128, "buttons": 0x80},
                {"t_ms": 1000, "throttle": 0, "brake": 255, "steer": 0, "buttons": 0},
            ],
            "lines": [
                {"t_ms": 0, "x": 1.0, "y": 0.0, "z": 2.0, "speed": 10.0},
                {"t_ms": 500, "x": 1.5, "y": 0.2, "z": 4.0, "speed": 22.0},
            ],
            "lap_times_ms": [lap, lap + 500],
            "items_used": [{"t_ms": 1200, "item_id": 1}, {"t_ms": 2400, "item_id": 14}],
        },
    }


def guest_element(**overrides):
    base = [0] * 24
    base[0] = "JPN0001"; base[2] = "MARIO"; base[10] = -1
    base[11], base[12] = 1, 2; base[13], base[14] = 14, 1; base[15], base[16] = 5, 3
    base[18], base[19], base[20] = 1100, 900, 500; base[21] = 2; base[23] = "0"
    for key, value in overrides.items():
        base[int(key[1:])] = value
    return base


def write_card(cards_dir, access, name, player=None):
    os.makedirs(cards_dir, exist_ok=True)
    card = {"name": name, "access_code": access, "chip_id": "X" * 32,
            "created": 1700000000}
    if player:
        card["player_name"] = player
    with open(os.path.join(cards_dir, access + ".json"), "w", encoding="utf-8") as fh:
        json.dump(card, fh)
    return card


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "clones")
        self.store = clone.CloneStore(self.dir)

    def test_two_owners_record_list_and_challenge(self):
        a = self.store.record(ACCESS_A, clone_body())
        self.assertEqual(a["owner_id"], ACCESS_A)
        self.assertEqual(a["account_id"], ACCESS_A)  # main-plane alias
        self.assertEqual(a["revision"], 1)
        self.assertEqual(a["schema"], "mkdx-clone/1")
        self.assertEqual(a["style"]["speed_rate"], 0.98)
        self.assertEqual(a["trace"]["lap_times_ms"], [45_000, 45_500])
        self.assertEqual(a["loadout"]["items"][1], {"id": 14, "level": 1})
        self.assertEqual(len(a["trace_hash"]), 64)
        self.assertTrue(os.path.isfile(os.path.join(self.dir, ACCESS_A + ".json")))

        listing = self.store.list(exclude_owner=ACCESS_B)
        self.assertEqual([r["clone_id"] for r in listing], [a["clone_id"]])

        reply = self.store.challenge(a["clone_id"], ACCESS_B, "challenger_win",
                                     "mkdx_course", [44_500])
        self.assertEqual(reply["clone"]["challenges"], 1)
        self.assertEqual(reply["clone"]["losses"], 1)
        self.assertEqual(reply["clone"]["wins"], 0)
        hist = self.store.history(a["clone_id"])
        self.assertEqual(hist[0]["outcome"], "challenger_win")
        self.assertEqual(hist[0]["challenger_owner_id"], ACCESS_B)

        with self.assertRaises(clone.CloneError) as cm:
            self.store.challenge(a["clone_id"], ACCESS_A, "clone_win")
        self.assertEqual(cm.exception.code, "self_challenge")
        self.assertEqual(cm.exception.status, 409)

    def test_rerecord_replaces_in_place_and_keeps_history(self):
        first = self.store.record(ACCESS_A, clone_body(speed=0.80))
        self.store.challenge(first["clone_id"], ACCESS_B, "clone_win")
        second = self.store.record(ACCESS_A, clone_body(speed=1.40, drift=1.10, lap=41_000))
        self.assertEqual(second["clone_id"], first["clone_id"])
        self.assertEqual(second["revision"], 2)
        self.assertNotEqual(second["trace_hash"], first["trace_hash"])
        self.assertEqual(second["style"]["speed_rate"], 1.40)
        self.assertEqual(second["challenges"], 1)
        self.assertEqual(second["wins"], 1)
        self.assertEqual(len(self.store.history(first["clone_id"])), 1)

    def test_delete_is_owner_scoped(self):
        rec = self.store.record(ACCESS_A, clone_body())
        self.assertFalse(self.store.delete(ACCESS_B, rec["clone_id"]))
        self.assertIsNotNone(self.store.get(rec["clone_id"]))
        self.assertTrue(self.store.delete(ACCESS_A, rec["clone_id"]))
        self.assertIsNone(self.store.get(rec["clone_id"]))

    def test_invalid_records_are_rejected(self):
        body = clone_body(); body["trace"] = {"course_id": "x"}
        with self.assertRaises(clone.CloneError) as cm:
            self.store.record(ACCESS_A, body)
        self.assertEqual(cm.exception.code, "empty_trace")

        body = clone_body(); body["style"]["speed_rate"] = 9.0
        with self.assertRaises(clone.CloneError) as cm:
            self.store.record(ACCESS_A, body)
        self.assertEqual(cm.exception.code, "invalid_speed_rate")

        body = clone_body(); body["loadout"]["items"] = [{"id": 1, "level": 0}] * 4
        with self.assertRaises(clone.CloneError) as cm:
            self.store.record(ACCESS_A, body)
        self.assertEqual(cm.exception.code, "invalid_items")

        body = clone_body(); body["trace"]["inputs"][2]["t_ms"] = 100
        with self.assertRaises(clone.CloneError) as cm:
            self.store.record(ACCESS_A, body)
        self.assertEqual(cm.exception.code, "invalid_inputs")

        with self.assertRaises(clone.CloneError) as cm:
            self.store.record("", clone_body())
        self.assertEqual(cm.exception.code, "owner_required")

    def test_export_import_roundtrip_into_fresh_store(self):
        rec = self.store.record(ACCESS_A, clone_body())
        self.store.challenge(rec["clone_id"], ACCESS_B, "draw")
        rec = self.store.get(rec["clone_id"])  # counters after the challenge
        path = os.path.join(self.tmp.name, "exported.clone.json")
        self.store.export_file(rec, path)
        with open(path, encoding="utf-8") as fh:
            exported = json.load(fh)
        self.assertEqual(exported["schema"], "mkdx-clone/1")
        self.assertNotIn("challenges_history", exported)

        fresh = clone.CloneStore(os.path.join(self.tmp.name, "fresh"))
        imported = fresh.import_file(path)  # owner from account_id alias
        self.assertEqual(imported[0]["clone_id"], rec["clone_id"])
        self.assertEqual(imported[0]["owner_id"], ACCESS_A)
        self.assertEqual(imported[0]["challenges"], 1)
        self.assertEqual(imported[0]["revision"], rec["revision"])
        # The guest element is identical across planes.
        self.assertEqual(clone.record_to_element(imported[0]),
                         clone.record_to_element(rec))

    def test_import_rejects_wrong_schema(self):
        path = os.path.join(self.tmp.name, "bad.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"schema": "wrong"}, fh)
        with self.assertRaises(clone.AvatarCloneError):
            clone.CloneStore(self.dir).import_file(path)

    def test_corrupt_files_are_skipped_not_fatal(self):
        self.store.record(ACCESS_A, clone_body())
        with open(os.path.join(self.dir, "broken.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        records = self.store.list()
        self.assertEqual(len(records), 1)
        self.assertGreaterEqual(self.store.skipped, 1)
        self.assertEqual(self.store.stats()["clones"], 1)

    def test_card_resolver_refreshes_display_name_only(self):
        store = clone.CloneStore(
            self.dir, card_resolver=lambda owner: {"player_name": "LUIGI", "name": "Card B"})
        rec = store.record(ACCESS_B, clone_body(name="RECORDED"))
        self.assertEqual(rec["display_name"], "LUIGI")
        self.assertEqual(rec["identity"]["name"], "LUIGI")
        self.assertEqual(rec["identity"]["kart"], 7)  # recorded fields kept


class GuestMappingTests(unittest.TestCase):
    def _record(self, **kw):
        rec = {"schema": "mkdx-clone/1", "clone_id": "clone_" + "a" * 24,
               "account_id": "acct_" + "b" * 16, "display_name": "MARIO"}
        rec.update(clone_body())
        rec.update(kw)
        return rec

    def test_record_maps_to_the_guest_element(self):
        out = clone.record_to_element(self._record())
        self.assertEqual(len(out), 24)
        self.assertEqual(out[0], "JPN00123")
        self.assertEqual(out[1], 13)
        self.assertEqual(out[2], "MARIO")
        self.assertEqual(out[3], 2); self.assertEqual(out[4], 1)
        self.assertEqual(out[5], 3); self.assertEqual(out[7], 7); self.assertEqual(out[9], 4)
        self.assertEqual(out[10], -1)  # unprinted 0xA8+0x5C (unnamed)
        self.assertEqual(out[11:17], [1, 2, 14, 1, 5, 3])
        self.assertEqual(out[17], 2)   # silver = ladder index 2
        self.assertEqual(out[18:21], [980, 760, 500])
        self.assertEqual(out[21], 2); self.assertEqual(out[22], 0); self.assertEqual(out[23], "0")

    def test_decode_reply_and_runtime_conversion(self):
        decoded = clone.decode_reply([0, [guest_element()]])
        c = decoded["clones"][0]
        self.assertEqual(c["name"], "MARIO")
        self.assertEqual(c["speed_rate"], 1100)
        self.assertEqual(clone.decode_reply([0, []]), {"result": 0, "clones": []})
        with self.assertRaises(clone.AvatarCloneError):
            clone.decode_reply([0, [guest_element()[:-1]]])
        with self.assertRaises(clone.AvatarCloneError):
            clone.decode_reply([0, [guest_element(n23="zz")]])
        rt = clone.runtime_from_source(c)
        self.assertEqual(rt["speed_rate"], 1.1)
        self.assertEqual(rt["item_lv_1"], 1)  # wire level is not copied by 0x7602F0
        self.assertEqual(rt["namcam_frame"], 0)

    def test_strings_truncated_and_missing_items_default(self):
        rec = self._record()
        rec["identity"] = dict(rec["identity"], name="N" * 80, place_id="P" * 40)
        rec["loadout"] = {"items": []}
        out = clone.record_to_element(rec)
        self.assertEqual(out[2], "N" * 31)
        self.assertEqual(out[0], "P" * 15)
        self.assertEqual(out[11:17], [-1, 1, -1, 1, -1, 1])

    def test_raw_source_record_decode(self):
        raw = bytearray(clone.SOURCE_SIZE)
        for off, text in ((0x00, b"JPN1"), (0x1C, b"MARIO")):
            raw[off:off + len(text)] = text
            struct.pack_into("<I", raw, off + 0x10, len(text))
            struct.pack_into("<I", raw, off + 0x14, 0x0F)
        struct.pack_into("<i", raw, 0x80, 1250)
        struct.pack_into("<i", raw, 0x8C, 4)
        src = clone.decode_source_record(bytes(raw))
        self.assertEqual(src["name"], "MARIO")
        self.assertEqual(src["speed_rate"], 1250)
        rt = clone.runtime_from_source(src)
        self.assertEqual(rt["speed_rate"], 1.25)
        self.assertEqual(rt["intelligence"], 4)
        with self.assertRaises(clone.AvatarCloneError):
            clone.decode_source_record(b"\0" * 8)

    def test_layout_tables_cover_the_records(self):
        self.assertEqual([r[0] for r in clone.ELEMENT_FIELDS], list(range(24)))
        for _i, _n, _k, off in clone.ELEMENT_FIELDS:
            self.assertLess(off, clone.SOURCE_SIZE)
        for off, _n, _s, _note in clone.RUNTIME_MAP:
            self.assertLess(off, clone.RUNTIME_SIZE)


class ConfigTests(unittest.TestCase):
    def test_fork_default_ini_has_clone_battles_off(self):
        cfg = clone.read_clone_config(os.path.join(ROOT, "hook", "mkdxhook.ini"))
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.max_guest_clones, 3)
        self.assertTrue(cfg.clones_dir.endswith("clones"))

    def test_custom_ini_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            ini = os.path.join(d, "mkdxhook.ini")
            clones = os.path.join(d, "myclones")
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write("[Options]\nCloneBattles = 1\n[Clone]\nDir = %s\nMaxGuestClones = 2\n" % clones)
            cfg = clone.read_clone_config(ini)
            self.assertTrue(cfg.enabled)
            self.assertEqual(cfg.clones_dir, clones)
            self.assertEqual(cfg.max_guest_clones, 2)
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write("[Clone]\nMaxGuestClones = 9\n")
            with self.assertRaises(clone.CloneError) as cm:
                clone.read_clone_config(ini)
            self.assertEqual(cm.exception.code, "invalid_max_guest_clones")


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.cards = os.path.join(d, "cards")
        self.clones = os.path.join(d, "clones")
        self.ini = os.path.join(d, "mkdxhook.ini")
        for access, name, player in ((ACCESS_A, "Card A", "MARIO"),
                                     (ACCESS_B, "Card B", "LUIGI"),
                                     (ACCESS_C, "Card C", "PEACH"),
                                     (ACCESS_D, "Card D", "TOAD")):
            write_card(self.cards, access, name, player)
        self._old = (server.INI, server.CARDS, dict(server.STATE))
        server.CARDS = self.cards
        server.STATE.clear(); server.STATE["card"] = ACCESS_A
        self.addCleanup(self._restore)

    def _restore(self):
        server.INI, server.CARDS, state = self._old
        server.STATE.clear(); server.STATE.update(state)

    def _ini(self, enabled):
        with open(self.ini, "w", encoding="utf-8") as fh:
            fh.write("[Options]\nCloneBattles = %d\n[Clone]\nDir = %s\nMaxGuestClones = 3\n"
                     % (1 if enabled else 0, self.clones))
        server.INI = self.ini

    def _seed(self):
        store = clone.CloneStore(self.clones,
                                 card_resolver=lambda o: clone.load_card_by_access(o, self.cards))
        store.record(ACCESS_B, clone_body(name="REC-B"))
        store.record(ACCESS_C, clone_body(name="REC-C"))
        store.record(ACCESS_D, clone_body(name="REC-D"))
        store.record(ACCESS_A, clone_body(name="REC-A"))

    def test_disabled_returns_guest_shaped_empty_reply(self):
        self._ini(False)
        self.assertEqual(server.h_avatar_get_data("/avatar/getData", [0, ""]), [0, []])

    def test_enabled_excludes_current_card_and_caps_at_three(self):
        self._ini(True); self._seed()
        body = server.h_avatar_get_data("/avatar/getData", [0, ""])
        self.assertEqual(body[0], 0)
        names = [c[2] for c in body[1]]
        self.assertEqual(len(names), 3)
        self.assertNotIn("MARIO", names)      # current card A excluded
        self.assertIn("LUIGI", names)          # card player_name refreshed B
        self.assertIn("PEACH", names)
        for el in body[1]:
            self.assertEqual(len(el), 24)

    def test_http_post_avatar_get_data(self):
        self._ini(True); self._seed()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
        port = srv.server_address[1]
        import threading
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:%d/avatar/getData" % port,
                data=json.dumps([0, "", 0, "18.16", 0, "JPN", "115", 3, 1, 2, 3]).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode())
            self.assertEqual(body[0], 0)
            self.assertEqual(len(body[1]), 3)
        finally:
            srv.shutdown(); srv.server_close()


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "clones")

    def _run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = clone.main(["--dir", self.dir, *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_record_list_export_import_to_guest(self):
        rc, out, err = self._run("record", "--owner", ACCESS_A, "--laps", "45000,45500",
                                 "--identity", '{"chara":3,"kart":7,"place_id":"JPN00123","rank_id":"silver"}')
        self.assertEqual(rc, 0, err)
        rec = json.loads(out)
        self.assertEqual(rec["trace"]["lap_times_ms"], [45_000, 45_500])

        rc, out, _ = self._run("list", "--exclude", ACCESS_B)
        self.assertEqual(rc, 0)
        self.assertEqual(len(json.loads(out)["clones"]), 1)

        exp = os.path.join(self.tmp.name, "a.clone.json")
        rc, out, err = self._run("export", "--owner", ACCESS_A, "--out", exp)
        self.assertEqual(rc, 0, err)

        fresh = os.path.join(self.tmp.name, "fresh")
        old = self.dir
        self.dir = fresh
        rc, out, err = self._run("import", exp)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["imported"][0]["clone_id"], rec["clone_id"])
        self.dir = old

        rc, out, err = self._run("to-guest", exp)
        self.assertEqual(rc, 0, err)
        body = json.loads(out)
        self.assertEqual(body[0], 0)
        self.assertEqual(body[1][0][7], 7)

        rc, out, err = self._run("decode-reply", exp)  # a record is not a reply: must fail cleanly
        self.assertEqual(rc, 1)
        self.assertIn("invalid_guest_clone", err)

        rc, out, _ = self._run("layout")
        self.assertEqual(rc, 0)
        self.assertIn("0xA8", out)

        rc, out, err = self._run("record", "--owner", ACCESS_A, "--laps", "10")
        self.assertEqual(rc, 1)  # lap below the 1000ms floor
        self.assertIn("invalid_lap_time", err)

    def test_stats_reports_live_gap(self):
        rc, out, _ = self._run("stats")
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(payload["store"]["schema"], "mkdx-clone/1")
        self.assertIn("sel=34", payload["live_gap"])


try:
    from agdx import config as gui_config
except Exception as exc:  # PySide6 is optional for the release CI unit step
    gui_config = None
    _GUI_IMPORT_ERROR = exc


@unittest.skipIf(gui_config is None, "PySide6 not installed")
class GuiSmokeTests(unittest.TestCase):
    def test_clone_tab_records_and_lists_a_clone(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication, QLabel
            app = QApplication.instance() or QApplication([])
        except Exception as exc:
            self.skipTest(f"Qt unavailable: {exc}")
        with tempfile.TemporaryDirectory() as d:
            cards = os.path.join(d, "cards")
            clones = os.path.join(d, "clones")
            write_card(cards, ACCESS_A, "Card A", "MARIO")
            ini = os.path.join(d, "mkdxhook.ini")
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write("[Card]\nAccessCode = %s\n[Clone]\nDir = %s\n" % (ACCESS_A, clones))
            old_ini, old_cards = gui_config.INI, paths.CARDS
            gui_config.INI = ini
            paths.CARDS = cards
            try:
                cfg = configparser.ConfigParser(interpolation=None, strict=False)
                cfg.optionxform = str
                cfg.add_section("Card")
                cfg.set("Card", "AccessCode", ACCESS_A)

                class FakeWin:
                    pass
                win = FakeWin()
                win.cfg = cfg
                win.status = QLabel()
                tab = gui_config.CloneTab(win)
                self.assertEqual(tab.list.count(), 0)
                tab.sp["chara"].setValue(3); tab.sp["kart"].setValue(7)
                tab.record_clone()
                self.assertEqual(tab.list.count(), 1)
                self.assertEqual(tab.sel()["owner_id"], ACCESS_A)
                self.assertEqual(tab.sel()["trace"]["lap_times_ms"], [45000])
            finally:
                gui_config.INI = old_ini
                paths.CARDS = old_cards


if __name__ == "__main__":
    unittest.main()
