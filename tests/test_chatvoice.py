#!/usr/bin/env python3
"""Host tests for the E5/E6 chat + voice overlay (agdx.chatvoice et al.).

No game, Wine, GPU, microphone or display is needed:

* the overlay/voice models are pure state machines (fake codec injected);
* the room chat log is the real vendored authority over UDP loopback;
* relay voice rides two real RelayBridges over the real GnRelay;
* direct voice is two UDP sockets on loopback;
* hub<->helper IPC is real TCP loopback with JSON lines.

A real-microphone test is deliberately absent (see agdx/chatvoice.py).
"""
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import chatvoice, world  # noqa: E402
from agdx.chat_overlay import ChatAction, ChatOverlay  # noqa: E402
from agdx.voice import (FRAME_SAMPLES, OpusCodec, VoiceMode, VoiceSession,
                        encode_mkxv, parse_mkxv, tone_frame,
                        voice_mode_from_name)  # noqa: E402
from agdx.world_gn import GnError  # noqa: E402


class FakeCodec:
    """Deterministic codec stand-in: encode never called while gated off."""

    available_flag = True
    error = ""

    def __init__(self):
        self.encode_calls = 0
        self.decode_calls = 0

    def available(self):
        return True

    def encode(self, samples):
        self.encode_calls += 1
        return b"FAKEOPUS" + bytes([len(samples) & 0xFF])

    def decode(self, packet):
        self.decode_calls += 1
        if packet.startswith(b"BAD"):
            raise ValueError("fake decode failure")
        return [7] * FRAME_SAMPLES


def _wait(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


# ---------------------------------------------------------------------------
# chat overlay model
# ---------------------------------------------------------------------------

class ChatOverlayTests(unittest.TestCase):
    def test_open_type_enter_sends_trimmed_and_closes(self):
        chat = ChatOverlay("MARIO")
        self.assertEqual(chat.key("x"), ChatAction.NONE)   # closed: ignored
        self.assertEqual(chat.composer(), "")
        self.assertEqual(chat.key("T"), ChatAction.OPEN)
        for ch in "  hi there  ":
            chat.key(ch)
        self.assertEqual(chat.key("ENTER"), ChatAction.SEND)
        self.assertEqual(chat.take_outgoing(), "hi there")
        self.assertEqual(chat.take_outgoing(), "")          # drained once
        self.assertFalse(chat.composing())
        self.assertEqual(chat.rows(), ["MARIO (you): hi there"])
        self.assertEqual(chat.sent(), 1)

    def test_t_while_open_types_literal_t_and_esc_cancels(self):
        chat = ChatOverlay("MARIO")
        chat.key("T")
        chat.key("t")
        chat.key("T")
        self.assertEqual(chat.composer(), "tt")             # C++ behaviour
        self.assertEqual(chat.key("ESC"), ChatAction.CLOSE)
        self.assertEqual(chat.take_outgoing(), "")
        self.assertEqual(chat.key("ENTER"), ChatAction.NONE)  # closed

    def test_empty_enter_closes_without_sending(self):
        chat = ChatOverlay("MARIO")
        chat.key("T")
        self.assertEqual(chat.key("ENTER"), ChatAction.CLOSE)
        self.assertEqual(chat.sent(), 0)
        self.assertEqual(chat.take_outgoing(), "")

    def test_backspace_and_composer_cap(self):
        chat = ChatOverlay("MARIO")
        chat.key("T")
        chat.key("a")
        chat.key("BACKSPACE")
        chat.key("BACKSPACE")                               # no-op on empty
        self.assertEqual(chat.composer(), "")
        for _ in range(250):
            chat.key("x")
        self.assertEqual(len(chat.composer()), 200)

    def test_quick_phrases_f5_to_f8_open_or_closed(self):
        chat = ChatOverlay("MARIO")
        for index, key in enumerate(("F5", "F6", "F7", "F8")):
            self.assertEqual(chat.key(key), ChatAction.QUICK_PHRASE)
            self.assertEqual(chat.take_outgoing(),
                             ["Good luck!", "Nice!", "Watch out!", "Thanks!"][index])
        self.assertFalse(chat.composing())
        chat.set_quick_phrases(["GG"])
        chat.key("F5")
        self.assertEqual(chat.take_outgoing(), "GG")
        chat.key("F6")                                      # no phrase 2 now
        self.assertEqual(chat.take_outgoing(), "")

    def test_receive_unread_mute_and_own_echo_folding(self):
        chat = ChatOverlay("MARIO")
        chat.key("T")
        for ch in "hello":
            chat.key(ch)
        chat.key("ENTER")
        chat.take_outgoing()
        chat.receive(9, -1, "MARIO", "hello", True)         # transport echo
        self.assertEqual(chat.line_count(), 1)              # folded, not doubled
        self.assertEqual(chat.lines()[0].seq, 9)
        chat.receive(10, 1, "BOWSER", "yo", False)
        self.assertEqual(chat.unread(), 1)
        self.assertEqual(chat.received(), 1)                # echo not counted
        chat.set_muted(1, True)
        chat.receive(11, 1, "BOWSER", "spam", False)
        self.assertEqual(chat.suppressed(), 1)
        self.assertEqual(chat.line_count(), 2)
        chat.set_muted(1, False)
        chat.receive(12, 1, "BOWSER", "again", False)
        self.assertEqual(chat.rows()[-1], "BOWSER: again")

    def test_tick_auto_hide_and_rows_scrolling(self):
        chat = ChatOverlay("MARIO")
        for seq in range(1, 10):
            chat.receive(seq, 1, "PEACH", f"line{seq}", False)
        self.assertTrue(chat.visible())
        chat.tick(100.0)                                    # window starts
        chat.tick(107.9)
        self.assertTrue(chat.visible())
        chat.tick(108.0)                                    # 8 s elapsed
        self.assertFalse(chat.visible())
        self.assertEqual(chat.unread(), 0)
        # history is retained for the next open; scroll walks it
        chat.key("T")
        self.assertEqual(chat.rows(3)[-1], "> _")
        chat.key("ESC")
        chat.scroll(3)
        self.assertEqual(chat.rows(2), ["PEACH: line5", "PEACH: line6"])
        chat.scroll(-99)
        self.assertEqual(chat.rows(2), ["PEACH: line8", "PEACH: line9"])

    def test_custom_open_key(self):
        chat = ChatOverlay("MARIO", open_key="F9")
        self.assertEqual(chat.key("T"), ChatAction.NONE)   # T no longer opens
        self.assertEqual(chat.key("F9"), ChatAction.OPEN)
        self.assertTrue(chat.composing())


# ---------------------------------------------------------------------------
# voice session model + MKXV
# ---------------------------------------------------------------------------

class VoiceSessionTests(unittest.TestCase):
    def _session(self, mode=VoiceMode.PUSH_TO_TALK):
        codec = FakeCodec()
        return VoiceSession(mode, codec=codec), codec

    def test_gating_matrix_never_encodes_while_not_transmitting(self):
        voice, codec = self._session()
        samples, _phase = tone_frame(0.0)
        # PTT up: nothing encodes, capture never wanted.
        self.assertFalse(voice.should_transmit())
        self.assertFalse(voice.wants_capture())
        self.assertTrue(voice.wants_playback())
        self.assertIsNone(voice.encode_frame(samples))
        self.assertEqual(codec.encode_calls, 0)
        # PTT held: encodes.
        self.assertTrue(voice.key_down("V"))
        self.assertTrue(voice.should_transmit())
        self.assertTrue(voice.wants_capture())
        self.assertIsNotNone(voice.encode_frame(samples))
        self.assertEqual(codec.encode_calls, 1)
        # Released: gated again.
        self.assertTrue(voice.key_up("v"))
        self.assertIsNone(voice.encode_frame(samples))
        self.assertEqual(codec.encode_calls, 1)

    def test_release_ptt_on_focus_loss(self):
        voice, _codec = self._session()
        self.assertFalse(voice.release_ptt())          # nothing held
        voice.key_down("V")
        self.assertTrue(voice.ptt_held())
        self.assertTrue(voice.release_ptt())           # focus-out safety net
        self.assertFalse(voice.ptt_held())
        self.assertFalse(voice.release_ptt())          # idempotent

    def test_mode_cycle_f3_and_mute_f4(self):
        voice, _codec = self._session(VoiceMode.OFF)
        self.assertFalse(voice.wants_playback())
        self.assertFalse(voice.should_transmit())
        order = []
        for _ in range(4):
            self.assertTrue(voice.key_down("F3"))
            order.append(voice.mode())
        self.assertEqual(order, [VoiceMode.PUSH_TO_TALK, VoiceMode.OPEN,
                                 VoiceMode.LISTEN, VoiceMode.OFF])
        voice.set_mode(VoiceMode.OPEN)
        self.assertTrue(voice.should_transmit())
        voice.key_down("F4")
        self.assertTrue(voice.muted())
        self.assertFalse(voice.should_transmit())
        self.assertFalse(voice.wants_capture())
        self.assertTrue(voice.wants_playback())             # mute is TX-only
        samples, _ = tone_frame(0.0)
        self.assertIsNone(voice.encode_frame(samples))
        voice.key_down("F4")
        self.assertIsNotNone(voice.encode_frame(samples))
        # listen: playback yes, capture/transmit no even with "V" held.
        # (The proven C++ key_down still records PTT held; gating is what
        # enforces the invariant, and set_mode(LISTEN) clears the flag.)
        voice.set_mode(VoiceMode.LISTEN)
        voice.key_down("V")
        self.assertFalse(voice.should_transmit())
        self.assertFalse(voice.wants_capture())
        voice.set_mode(VoiceMode.LISTEN)
        self.assertFalse(voice.ptt_held())

    def test_decode_drops_malformed_and_counts(self):
        voice, _codec = self._session()
        self.assertIsNone(voice.decode_packet(None))
        self.assertIsNone(voice.decode_packet(b""))
        self.assertIsNone(voice.decode_packet(b"x" * 1501))
        self.assertIsNone(voice.decode_packet(b"BAD packet"))
        stats = voice.stats()
        self.assertEqual(stats.frames_dropped, 4)
        self.assertEqual(stats.frames_decoded, 0)
        pcm = voice.decode_packet(b"goodpacket")
        self.assertEqual(len(pcm), FRAME_SAMPLES)
        # received counts the BAD packet too (incremented before decode,
        # exactly like the proven C++ VoiceSession::decode_packet).
        self.assertEqual(voice.stats().frames_received, 2)
        self.assertEqual(voice.stats().frames_decoded, 1)

    def test_bad_frame_size_never_encodes(self):
        voice, codec = self._session(VoiceMode.OPEN)
        self.assertIsNone(voice.encode_frame([0] * 100))
        self.assertIsNone(voice.encode_frame(None))
        self.assertEqual(codec.encode_calls, 0)

    def test_mode_names_and_tone_rms(self):
        self.assertEqual(voice_mode_from_name("ptt"), VoiceMode.PUSH_TO_TALK)
        self.assertEqual(voice_mode_from_name("push-to-talk"),
                         VoiceMode.PUSH_TO_TALK)
        self.assertEqual(voice_mode_from_name("open-mic"), VoiceMode.OPEN)
        self.assertEqual(voice_mode_from_name("nonsense"), VoiceMode.OFF)
        samples, _phase = tone_frame(0.0)
        self.assertEqual(len(samples), FRAME_SAMPLES)
        rms = (sum((s / 32768.0) ** 2 for s in samples) / len(samples)) ** 0.5
        self.assertAlmostEqual(rms, 0.0216, places=3)

    def test_mkxv_roundtrip_and_rejects(self):
        wire = encode_mkxv(0x1020304, 3, b"OPUS")
        seq, slot, payload = parse_mkxv(wire)
        self.assertEqual((seq, slot, payload), (0x1020304, 3, b"OPUS"))
        with self.assertRaises(ValueError):
            parse_mkxv(b"MKXV\x01")                          # short
        with self.assertRaises(ValueError):
            parse_mkxv(b"XXXX\x01" + b"\x00" * 6 + b"a")     # bad magic
        bad_version = b"MKXV\x02" + wire[5:]
        with self.assertRaises(ValueError):
            parse_mkxv(bad_version)
        with self.assertRaises(ValueError):
            encode_mkxv(0, 256, b"x")
        with self.assertRaises(ValueError):
            encode_mkxv(0, 0, b"")


class OpusRealTests(unittest.TestCase):
    def setUp(self):
        self.codec = OpusCodec()

    def tearDown(self):
        self.codec.close()

    @unittest.skipUnless(OpusCodec().available(), "libopus not present")
    def test_real_opus_roundtrip(self):
        voice = VoiceSession(VoiceMode.PUSH_TO_TALK, codec=self.codec)
        samples, _phase = tone_frame(0.0)
        self.assertIsNone(voice.encode_frame(samples))      # PTT up
        voice.key_down("V")
        packet = voice.encode_frame(samples)
        self.assertIsNotNone(packet)
        self.assertLessEqual(len(packet), 512)
        decoded = voice.decode_packet(packet)
        self.assertEqual(len(decoded), FRAME_SAMPLES)
        self.assertGreater(voice.stats().peak_rms, 0.005)
        self.assertIsNone(voice.decode_packet(b"\xff" * 32 + b"junk"))

    @unittest.skipUnless(OpusCodec().available(), "libopus not present")
    def test_loopback_function(self):
        result = chatvoice.run_voice_loopback()
        self.assertTrue(result["ok"], result)
        self.assertGreaterEqual(result["sent"], 45)
        self.assertGreater(result["peak_rms"], 0.005)
        self.assertEqual(result["codec"], "opus")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

class ChatVoiceConfigTests(unittest.TestCase):
    def _ini(self, text):
        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".ini", delete=False, encoding="utf-8")
        tmp.write(text)
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        return tmp.name

    def test_fork_template_defaults(self):
        cfg = chatvoice.read_config(os.path.join(ROOT, "hook", "mkdxhook.ini"))
        self.assertTrue(cfg.chat_enabled)
        self.assertEqual(cfg.open_key, "T")
        self.assertEqual(cfg.quick_phrases,
                         ["Good luck!", "Nice!", "Watch out!", "Thanks!"])
        self.assertEqual(cfg.voice_mode, "off")
        self.assertEqual(cfg.voice_transport, "relay")
        self.assertEqual(cfg.voice_port, 0)
        self.assertEqual((cfg.ptt_key, cfg.cycle_key, cfg.mute_key),
                         ("V", "F3", "F4"))

    def test_explicit_values_and_aliases(self):
        cfg = chatvoice.read_config(self._ini(
            "[Chat]\nEnabled = 0\nOpenKey = F9\nQuickPhrase1 = GLHF!\n"
            "PollSeconds = 0.25\n[Voice]\nMode = push-to-talk\n"
            "Transport = DIRECT\nPort = 20500\nDirectHost = 192.168.1.9\n"
            "PttKey = B\nCycleKey = F10\nMuteKey = F11\n"))
        self.assertFalse(cfg.chat_enabled)
        self.assertEqual(cfg.open_key, "F9")
        self.assertEqual(cfg.quick_phrases[0], "GLHF!")
        self.assertEqual(cfg.quick_phrases[1], "Nice!")     # default kept
        self.assertEqual(cfg.poll_seconds, 0.25)
        self.assertEqual(cfg.voice_mode, "ptt")
        self.assertEqual(cfg.voice_transport, "direct")
        self.assertEqual(cfg.voice_port, 20500)
        self.assertTrue(cfg.voice_on)

    def test_invalid_values_raise(self):
        for text in ("[Voice]\nMode = shout\n",
                     "[Voice]\nTransport = carrier-pigeon\n",
                     "[Voice]\nPort = 70000\n",
                     "[Voice]\nPort = soon\n",
                     "[Chat]\nPollSeconds = 0.01\n",
                     "[Chat]\nOpenKey = V\n[Voice]\nPttKey = V\n",
                     "[Voice]\nCycleKey = F5\n",
                     "[Chat]\nOpenKey = ENTER\n",
                     "[Chat]\nOpenKey = has space\n"):
            with self.assertRaises(chatvoice.ChatVoiceError, msg=text):
                chatvoice.read_config(self._ini(text))

    def test_check_info_with_fake_codec(self):
        info = chatvoice.check_info(
            chatvoice.ChatVoiceConfig(voice_mode="listen"), codec=FakeCodec())
        self.assertTrue(info["ok"])
        self.assertTrue(info["opus_available"])
        self.assertEqual(info["voice_mode"], "listen")


# ---------------------------------------------------------------------------
# room chat over the real authority (SeatAgent)
# ---------------------------------------------------------------------------

def _joined_pair(capacity=2, voice_ports=(0, 0), names=("MARIO", "BOWSER")):
    """Start an embedded service and join two seats; caller cleans up."""
    base = world.WorldConfig(enabled=True, service="1", host="127.0.0.1",
                             bind="127.0.0.1", control_port=0, relay_port=0)
    svc = world.WorldService(base)
    ep = svc.start()
    agents = []
    try:
        for i in range(2):
            cfg = world.WorldConfig(
                enabled=True, service="0", host="127.0.0.1",
                control_port=ep["control_port"], relay_port=ep["relay_port"],
                peer_seed=f"chatvoice-{i}-{capacity}-{voice_ports[i]}",
                capacity=capacity, display_name=names[i], queue_timeout=5,
                voice_port=voice_ports[i])
            agent = world.SeatAgent(cfg)
            agent.register()
            agents.append(agent)
        threads = [threading.Thread(target=a.queue) for a in agents]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        for a in agents:
            if not a.you.get("room_id"):
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not a.you.get("room_id"):
                    a.heartbeat()
                    time.sleep(0.05)
        if not all(a.you.get("room_id") for a in agents):
            raise AssertionError("seats did not form a room")
    except BaseException:
        for a in agents:
            a.leave()
            a.close()
        svc.stop()
        raise
    return svc, ep, agents


def _stop_pair(svc, agents):
    for a in agents:
        a.leave()
        a.close()
    svc.stop()


class RoomChatTests(unittest.TestCase):
    def test_chat_send_history_names_and_idempotency(self):
        svc, _ep, agents = _joined_pair()
        try:
            a, b = agents
            sent = a.chat_send("hello room", "cid-1")
            self.assertEqual(sent["message"]["text"], "hello room")
            self.assertEqual(sent["message"]["display_name"], "MARIO")
            self.assertFalse(sent["idempotent"])
            again = a.chat_send("hello room", "cid-1")
            self.assertTrue(again["idempotent"])
            self.assertEqual(again["message"]["seq"],
                             sent["message"]["seq"])
            with self.assertRaises(GnError) as caught:
                a.chat_send("different text", "cid-1")
            self.assertEqual(caught.exception.code, "message_conflict")

            b.chat_send("hi there", "cid-2")
            history = b.chat_history(after=0)
            self.assertEqual([m["display_name"] for m in history["messages"]],
                             ["MARIO", "BOWSER"])
            page = b.chat_history(after=history["next_after"])
            self.assertEqual(page["messages"], [])
            self.assertEqual(page["next_after"], history["next_after"])
        finally:
            _stop_pair(svc, agents)

    def test_chat_validation_matches_authority(self):
        svc, _ep, agents = _joined_pair()
        try:
            a, _b = agents
            for text, code in (("   ", "empty_message"),
                               ("a\x07b", "invalid_text"),
                               ("x" * 513, "message_too_long")):
                with self.assertRaises(GnError) as caught:
                    a.chat_send(text, "bad-" + code)
                self.assertEqual(caught.exception.code, code)
        finally:
            _stop_pair(svc, agents)

    def test_chat_log_is_bounded(self):
        svc, _ep, agents = _joined_pair()
        try:
            a, b = agents
            for i in range(201):
                a.chat_send(f"line {i + 1}", f"bulk-{i}")
            history = b.chat_history(after=0, limit=50)
            self.assertEqual(history["history_size"], 200)
            self.assertEqual(history["messages"][0]["seq"], 2)
            self.assertEqual(history["messages"][0]["text"], "line 2")
        finally:
            _stop_pair(svc, agents)

    def test_voice_port_is_advertised_in_participant_table(self):
        svc, _ep, agents = _joined_pair(voice_ports=(23456, 0))
        try:
            a, b = agents
            a.heartbeat()
            mine = [r for r in b.participants()
                    if r["slot"] == a.slot]
            self.assertEqual(len(mine), 1)
            self.assertEqual(mine[0]["voice_port"], 23456)
            self.assertEqual(mine[0]["display_name"], "MARIO")
        finally:
            _stop_pair(svc, agents)

    def test_chat_before_join_is_a_world_error(self):
        cfg = world.WorldConfig(enabled=True, host="127.0.0.1",
                                control_port=1, capacity=2)
        agent = world.SeatAgent(cfg)
        try:
            with self.assertRaises(world.WorldError):
                agent.chat_send("nowhere", "cid")
        finally:
            agent.close()


# ---------------------------------------------------------------------------
# relay voice over two RelayBridges + GnRelay
# ---------------------------------------------------------------------------

class RelayVoiceTests(unittest.TestCase):
    def test_bridge_voice_both_directions(self):
        svc, ep, agents = _joined_pair()
        bridges = []
        socks = []
        try:
            a, b = agents
            relay = a.you["relay"]
            room_id = int(relay["room_id"], 16)
            key = bytes.fromhex(relay["key"])
            got = {"a": [], "b": []}
            events = {"a": threading.Event(), "b": threading.Event()}

            def make_bridge(tag):
                left, right = socket.socketpair(socket.AF_UNIX,
                                                socket.SOCK_STREAM)
                socks.append((left, right))
                bridge = world.RelayBridge(
                    "127.0.0.1", int(relay["port"]), room_id, key,
                    os.dup(right.fileno()), "eth0",
                    voice_callback=lambda slot, data, tag=tag: (
                        got[tag].append((slot, data)), events[tag].set()))
                bridge.hello()
                bridge.start()
                bridges.append(bridge)
                return bridge

            bridge_a = make_bridge("a")
            bridge_b = make_bridge("b")
            wire = encode_mkxv(7, 0, b"OPUSFRAME-A")
            self.assertTrue(bridge_a.send_voice(wire))
            self.assertTrue(events["b"].wait(timeout=5))
            self.assertEqual(got["b"][0][1], wire)
            self.assertEqual(got["b"][0][0], bridge_a.slot)   # relay-stamped

            wire_b = encode_mkxv(3, 0, b"OPUSFRAME-B")
            self.assertTrue(bridge_b.send_voice(wire_b))
            self.assertTrue(events["a"].wait(timeout=5))
            self.assertEqual(got["a"][0][1], wire_b)
            snap_a = bridge_a.snapshot()
            self.assertGreaterEqual(snap_a["voices_in"], 1)
            self.assertGreaterEqual(snap_a["voices_out"], 1)
        finally:
            for bridge in bridges:
                bridge.stop()
            for left, right in socks:
                for sock in (left, right):
                    try:
                        sock.close()
                    except OSError:
                        pass
            _stop_pair(svc, agents)


# ---------------------------------------------------------------------------
# direct MKXV transport
# ---------------------------------------------------------------------------

class DirectVoiceTests(unittest.TestCase):
    def test_loopback_exchange_and_malformed_drop(self):
        got = []
        event = threading.Event()

        def on_datagram(slot, data, _addr):
            got.append((slot, data))
            event.set()

        rx = chatvoice.DirectVoiceTransport("127.0.0.1", 0, on_datagram)
        tx = chatvoice.DirectVoiceTransport("127.0.0.1", 0)
        try:
            rx.start()
            tx.start()
            tx.set_peers({1: ("127.0.0.1", rx.port)})
            wire = encode_mkxv(11, 1, b"OPUSDIRECT")
            self.assertEqual(tx.send(wire), 1)
            self.assertTrue(event.wait(timeout=5))
            self.assertEqual(got[0], (1, wire))
            junk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            junk.sendto(b"not a voice packet", ("127.0.0.1", rx.port))
            junk.close()
            self.assertTrue(_wait(lambda: rx.snapshot()["dropped"] >= 1))
        finally:
            tx.stop()
            rx.stop()


# ---------------------------------------------------------------------------
# hub <-> helper IPC (play-side transport in play.py)
# ---------------------------------------------------------------------------

class _FakeRoomTransport:
    """In-test stand-in for play._PlayChatVoiceTransport."""

    def __init__(self):
        self.messages = []
        self.sent_voice = []
        self._ids = {}

    def add(self, peer_id, name, slot, text):
        row = {"seq": len(self.messages) + 1, "peer_id": peer_id,
               "display_name": name, "slot": slot, "text": text,
               "round": 1}
        self.messages.append(row)
        return row

    def chat_send(self, text, client_id):
        if client_id in self._ids:
            return {"message": self._ids[client_id], "idempotent": True}
        row = self.add("peer-a", "MARIO", 0, text)
        self._ids[client_id] = row
        return {"message": row, "idempotent": False}

    def chat_history(self, after, limit):
        rows = [m for m in self.messages if m["seq"] > after][:limit]
        return {"messages": rows,
                "next_after": rows[-1]["seq"] if rows else after}

    def send_voice(self, mkxv):
        self.sent_voice.append(bytes(mkxv))
        return True


class HubCoreTests(unittest.TestCase):
    def test_chat_and_voice_over_ipc(self):
        fake = _FakeRoomTransport()
        fake.add("peer-b", "BOWSER", 1, "hi there")
        cfg = chatvoice.ChatVoiceConfig(
            chat_enabled=True, voice_mode="ptt", voice_transport="relay",
            poll_seconds=0.05)
        hub = chatvoice.ChatVoiceHub(fake, cfg, own_slot=0,
                                     log=lambda _m: None)
        host, port = hub.start()
        played = []
        core = chatvoice.ChatVoiceClientCore(
            cfg, name="MARIO", slot=0, peer_id="peer-a", codec=FakeCodec(),
            on_pcm=lambda slot, pcm: played.append((slot, pcm)) or True)
        try:
            core.connect(host, port, hub.token)
            self.assertTrue(_wait(lambda: bool(core.welcome)))
            self.assertTrue(_wait(lambda: any(
                "hi there" in row for row in core.overlay.rows())))
            # Compose and send: T, text, Enter.  The hub appends it as our
            # own message and the poll echo folds into the optimistic line.
            core.key_press("T")
            for ch in "hello room":
                core.key_press(ch)
            core.key_press("ENTER")
            self.assertTrue(_wait(lambda: bool(fake.messages)
                                  and fake.messages[-1]["text"] == "hello room"))
            self.assertTrue(_wait(lambda: core.overlay.lines()[-1].seq ==
                                  fake.messages[-1]["seq"]))
            own = [ln for ln in core.overlay.lines()
                   if ln.text == "hello room"]
            self.assertEqual(len(own), 1)

            # Voice: PTT held -> captured frame reaches the room transport.
            core.key_press("V")
            self.assertTrue(core.voice.ptt_held())
            samples, _phase = tone_frame(0.0)
            self.assertTrue(core.capture_pcm(samples))
            self.assertTrue(_wait(lambda: len(fake.sent_voice) == 1))
            seq, slot, payload = parse_mkxv(fake.sent_voice[0])
            self.assertEqual((seq, slot), (0, 0))
            self.assertTrue(payload.startswith(b"FAKEOPUS"))
            core.key_release("V")
            self.assertFalse(core.capture_pcm(samples))     # PTT up: gated
            time.sleep(0.1)
            self.assertEqual(len(fake.sent_voice), 1)

            # Inbound voice: decoded and played in ptt mode; in off mode it
            # is still decoded (counters) but never played.
            hub.on_voice(1, encode_mkxv(0, 1, b"FAKEOPUSxx"))
            self.assertTrue(_wait(lambda: len(played) == 1))
            self.assertEqual(core.voice.stats().frames_played, 1)
            core.voice.set_mode(VoiceMode.OFF)
            hub.on_voice(1, encode_mkxv(1, 1, b"FAKEOPUSyy"))
            self.assertTrue(_wait(
                lambda: core.voice.stats().frames_decoded >= 2))
            self.assertEqual(len(played), 1)
        finally:
            core.disconnect()
            hub.stop()

    def test_bad_token_rejected_but_hub_survives(self):
        fake = _FakeRoomTransport()
        cfg = chatvoice.ChatVoiceConfig(poll_seconds=0.05)
        hub = chatvoice.ChatVoiceHub(fake, cfg, own_slot=0,
                                     log=lambda _m: None)
        host, port = hub.start()
        core = chatvoice.ChatVoiceClientCore(
            cfg, name="MARIO", slot=0, peer_id="peer-a", codec=FakeCodec())
        try:
            bad = socket.create_connection((host, port), timeout=5)
            try:
                bad.sendall(b'{"type":"hello","token":"wrong","name":"X",'
                            b'"slot":3,"peer_id":"peer-x"}\n')
                bad.settimeout(3)
                try:
                    self.assertEqual(bad.recv(4096), b"")   # dropped
                except (ConnectionResetError, BrokenPipeError):
                    pass
            finally:
                bad.close()
            core.connect(host, port, hub.token)
            self.assertTrue(_wait(lambda: bool(core.welcome)))
        finally:
            core.disconnect()
            hub.stop()


class PlayTransportTests(unittest.TestCase):
    def test_play_transport_chat_and_direct_voice(self):
        from agdx.play import _PlayChatVoiceTransport
        # Peer B advertises voice_port 0 first; re-queue is complex, so give
        # B a real direct listener port up front (bound then released).
        probe_sock, probe_port = chatvoice.allocate_udp_socket("127.0.0.1", 0)
        probe_sock.close()
        svc, _ep, agents = _joined_pair(voice_ports=(0, probe_port))
        received = []
        event = threading.Event()
        listener = chatvoice.DirectVoiceTransport(
            "127.0.0.1", probe_port,
            on_datagram=lambda slot, data, _a: (received.append((slot, data)),
                                                event.set()))
        transport = None
        try:
            a, _b = agents
            listener.start()
            fake_online = types.SimpleNamespace(agent=a, bridge=None)
            cfg = chatvoice.ChatVoiceConfig(
                voice_mode="ptt", voice_transport="direct")
            transport = _PlayChatVoiceTransport(fake_online, cfg)
            sent = transport.chat_send("via play transport", "cid-play-1")
            self.assertEqual(sent["message"]["text"], "via play transport")
            history = transport.chat_history(after=0, limit=10)
            self.assertEqual(len(history["messages"]), 1)
            # Direct voice dials the peer's advertised port (excluding self).
            self.assertEqual(transport.start_direct(0), transport.direct.port)
            wire = encode_mkxv(0, a.slot, b"OPUSPLAY")
            self.assertTrue(transport.send_voice(wire))
            self.assertTrue(event.wait(timeout=5))
            self.assertEqual(received[0][1], wire)
            # Relay transport with no bridge drops (and warns once).
            relay_cfg = chatvoice.ChatVoiceConfig(
                voice_mode="ptt", voice_transport="relay")
            relay_transport = _PlayChatVoiceTransport(fake_online, relay_cfg)
            try:
                self.assertFalse(relay_transport.send_voice(wire))
            finally:
                relay_transport.close()
        finally:
            if transport is not None:
                transport.close()
            listener.stop()
            _stop_pair(svc, agents)


if __name__ == "__main__":
    unittest.main()
