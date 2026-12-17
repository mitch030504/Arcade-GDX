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
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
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


class FakeAudioSource:
    """Capture-device stand-in: records open/close like QAudioSource."""

    def __init__(self, log, name="mic"):
        self.log = log
        self.name = name
        self.stopped = False

    def stop(self):
        self.stopped = True
        self.log.append(f"stop:{self.name}")


class FakeFecCodec(FakeCodec):
    """Fake codec that also supports FEC and PLC, marking their output.

    Normal decode returns ``[seq] * 4`` (the payload starts with the 2-byte
    sequence number), FEC returns ``[-2] * 4`` and concealment ``[-1] * 4`` so
    a test can tell which recovery path produced a frame.
    """

    def __init__(self):
        super().__init__()
        self.decoded = []
        self.fec_calls = []
        self.conceal_calls = 0

    def decode(self, packet):
        self.decode_calls += 1
        self.decoded.append(bytes(packet))
        return [int.from_bytes(packet[:4], "big")] * 4

    def decode_fec(self, packet):
        self.fec_calls.append(bytes(packet))
        return [-2] * 4

    def conceal(self):
        self.conceal_calls += 1
        return [-1] * 4


class JitterHarness:
    """Drive ``VoiceSession.receive_packet`` with an explicit clock."""

    def __init__(self, codec=None, **kwargs):
        self.codec = codec if codec is not None else FakeFecCodec()
        self.voice = VoiceSession(VoiceMode.LISTEN, codec=self.codec, **kwargs)
        self.out = []
        self.t = 0.0

    def send(self, seq, at=None, slot=1, payload=None):
        at = self.t if at is None else at
        self.t = max(self.t, at)
        payload = payload if payload is not None else \
            (seq & 0xFFFFFFFF).to_bytes(4, "big") + b"!"
        frames = self.voice.receive_packet(slot, seq, payload, now=at)
        self.out.extend(frames)
        return frames

    def tick(self, at=None):
        at = self.t if at is None else at
        self.t = max(self.t, at)
        for _slot, pcm in self.voice.tick(at):
            self.out.append(pcm)

    def flush(self, extra=0.5):
        self.tick(self.t + extra)

    def seqs(self):
        return [frame[0] for frame in self.out if frame]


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
                             ["Good luck!", "Good game!", "Nice race!", "One more?"][index])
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


class BackgroundMicTests(unittest.TestCase):
    """Open-mic capture follows helper focus; PTT never sticks.

    A fake audio source stands in for QtMultimedia's QAudioSource, so the
    capture open/close transitions are pure logic (no microphone, no Qt).
    """

    def _open_session(self):
        codec = FakeCodec()
        return VoiceSession(VoiceMode.OPEN, codec=codec), codec

    def test_open_mic_capture_opens_and_closes_with_focus(self):
        voice, _codec = self._open_session()
        log, opened = [], []

        def open_source():
            source = FakeAudioSource(log, f"mic{len(opened)}")
            opened.append(source)
            log.append("open")
            return source

        capture = chatvoice.CaptureController(open_source)
        # Foreground: opened once and kept across timer ticks.
        self.assertEqual(capture.sync(voice.wants_capture()), "opened")
        self.assertEqual(capture.sync(voice.wants_capture()), "")
        self.assertEqual(len(opened), 1)
        # Background: closed, and never reopened while unfocused.
        self.assertTrue(voice.set_background(True))
        self.assertFalse(voice.wants_capture())
        self.assertEqual(capture.sync(voice.wants_capture()), "closed")
        for _ in range(3):
            self.assertEqual(capture.sync(voice.wants_capture()), "")
        self.assertEqual((capture.opened, capture.closed), (1, 1))
        self.assertTrue(opened[0].stopped)
        self.assertEqual(log, ["open", "stop:mic0"])
        # Foreground again: reopened exactly once.
        self.assertTrue(voice.set_background(False))
        self.assertEqual(capture.sync(voice.wants_capture()), "opened")
        self.assertEqual(len(opened), 2)

    def test_background_blocks_open_mic_encoding(self):
        voice, codec = self._open_session()
        samples, _phase = tone_frame(0.0)
        self.assertTrue(voice.should_transmit())
        self.assertTrue(voice.set_background(True))
        self.assertFalse(voice.should_transmit())
        self.assertFalse(voice.wants_capture())
        self.assertIsNone(voice.encode_frame(samples))
        self.assertEqual(codec.encode_calls, 0)
        self.assertTrue(voice.set_background(False))
        self.assertIsNotNone(voice.encode_frame(samples))

    def test_ptt_focus_loss_releases_and_never_sticks(self):
        voice = VoiceSession(VoiceMode.PUSH_TO_TALK, codec=FakeCodec())
        self.assertTrue(voice.key_down("V"))
        self.assertTrue(voice.ptt_held())
        self.assertTrue(voice.set_background(True))
        self.assertFalse(voice.ptt_held())
        self.assertFalse(voice.should_transmit())
        self.assertFalse(voice.set_background(True))        # idempotent
        self.assertTrue(voice.set_background(False))
        self.assertFalse(voice.ptt_held())                  # stays released
        self.assertFalse(voice.should_transmit())
        self.assertTrue(voice.key_down("V"))               # re-arms
        self.assertTrue(voice.should_transmit())

    def test_capture_source_failure_is_reported_not_fatal(self):
        def broken():
            raise RuntimeError("no audio input device")

        capture = chatvoice.CaptureController(broken)
        self.assertEqual(capture.sync(True), "")
        self.assertIsNone(capture.source)
        self.assertEqual(capture.error, "no audio input device")
        self.assertEqual(capture.sync(False), "")
        self.assertFalse(capture.is_open())

    def test_core_focus_toggles_and_keeps_ptt_released(self):
        cfg = chatvoice.ChatVoiceConfig(voice_mode="open")
        codec = FakeCodec()
        core = chatvoice.ChatVoiceClientCore(cfg, codec=codec)
        samples, _phase = tone_frame(0.0)
        self.assertTrue(core.set_focus(False))
        self.assertFalse(core.set_focus(False))             # idempotent
        self.assertFalse(core.voice.wants_capture())
        core.capture_pcm(samples)                           # no socket: dropped
        self.assertEqual(codec.encode_calls, 0)
        self.assertTrue(core.set_focus(True))
        self.assertTrue(core.voice.wants_capture())
        core.capture_pcm(samples)
        self.assertEqual(codec.encode_calls, 1)
        # PTT through the core: focus loss drops it, focus regain does not
        # re-arm it (the key was never seen pressed again).
        core.voice.set_mode(VoiceMode.PUSH_TO_TALK)
        core.key_press("V")
        self.assertTrue(core.voice.ptt_held())
        core.set_focus(False)
        self.assertFalse(core.voice.ptt_held())
        core.set_focus(True)
        self.assertFalse(core.voice.ptt_held())
        self.assertFalse(core.voice.should_transmit())


try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except Exception:  # noqa: BLE001 - Qt is an optional dependency
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class OffscreenFocusSmokeTests(unittest.TestCase):
    """Drive real Qt focus events through the helper's event handlers.

    The capture controller is replaced by a recorder in the subprocess (the
    helper looks it up as a module global), so no microphone is touched: the
    recorded ``wanted`` sequence proves the chain Qt event -> core ->
    VoiceSession -> capture decision.
    """

    def test_focus_events_close_and_reopen_open_mic(self):
        code = textwrap.dedent("""
            import json
            from PySide6.QtCore import QEvent, QTimer
            from PySide6.QtGui import QFocusEvent
            from PySide6.QtWidgets import QApplication
            import agdx.chatvoice as cv

            instances = []
            state = {"scheduled": False}

            def leave():
                app = QApplication.instance()
                window = [w for w in app.topLevelWidgets() if w.isWindow()][0]
                QApplication.sendEvent(
                    window, QFocusEvent(QEvent.Type.FocusOut))
                QTimer.singleShot(
                    120, lambda: QApplication.sendEvent(
                        window, QFocusEvent(QEvent.Type.FocusIn)))

            class RecordingCapture:
                error = ""
                def __init__(self, open_source, close_source=None):
                    self.wanted = []
                    instances.append(self)
                def sync(self, wanted):
                    self.wanted.append(bool(wanted))
                    if not state["scheduled"]:
                        state["scheduled"] = True
                        QTimer.singleShot(60, leave)
                    return ""
            cv.CaptureController = RecordingCapture

            class FakeCodec:
                available_flag = True
                error = ""
                def available(self):
                    return True
                def encode(self, samples):
                    return b"FAKE"

            core = cv.ChatVoiceClientCore(
                cv.ChatVoiceConfig(voice_mode="open"), name="SMOKE",
                codec=FakeCodec())

            rc = cv.run_overlay_window(core, exit_after_ms=1500)
            wanted = instances[0].wanted if instances else []
            print("WANTED=" + json.dumps(wanted))
            raise SystemExit(rc)
        """)
        env = dict(os.environ)
        env.update({"QT_QPA_PLATFORM": "offscreen",
                    "PULSE_SERVER": "/nonexistent-for-tests",
                    "PYTHONPATH": ROOT})
        res = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0,
                         f"stdout={res.stdout}\nstderr={res.stderr}")
        wanted_line = [line for line in res.stdout.splitlines()
                       if line.startswith("WANTED=")]
        self.assertEqual(len(wanted_line), 1, res.stdout)
        wanted = json.loads(wanted_line[0][len("WANTED="):])
        self.assertTrue(wanted, "capture was never synced")
        self.assertTrue(wanted[0])                     # capture before focus loss
        self.assertIn(False, wanted)                   # closed in background
        self.assertIn(True, wanted[wanted.index(False):])  # reopened on regain


class JitterBufferTests(unittest.TestCase):
    """Receive-path jitter buffering, FEC lookahead and PLC accounting."""

    def test_in_order_plays_every_frame_once_in_order(self):
        h = JitterHarness()
        for seq in range(20):
            h.send(seq, at=seq * 0.02)
        h.flush()
        self.assertEqual(h.seqs(), list(range(20)))
        stats = h.voice.stats()
        self.assertEqual(stats.frames_concealed, 0)
        self.assertEqual(stats.frames_fec, 0)
        self.assertEqual(stats.frames_late, 0)
        self.assertEqual(stats.frames_duplicate, 0)
        self.assertEqual(stats.jitter_delay_ms, 40.0)    # two-frame pre-roll

    def test_reordered_pairs_are_played_in_sequence_order(self):
        h = JitterHarness()
        t = 0.0
        for pair in range(10):
            first, second = pair * 2, pair * 2 + 1
            h.send(second, at=t)          # next frame arrives first
            h.send(first, at=t + 0.001)   # previous frame arrives late
            t += 0.02
        h.flush()
        self.assertEqual(h.seqs(), list(range(20)))
        self.assertEqual(h.voice.stats().frames_late, 0)

    def test_lost_packet_uses_fec_from_next_packet(self):
        h = JitterHarness()
        for seq in (0, 1, 2, 4):
            h.send(seq, at=seq * 0.02)
        h.tick(0.10)
        h.tick(0.12)
        self.assertEqual(h.codec.fec_calls,
                         [(4).to_bytes(4, "big") + b"!"])
        self.assertEqual(h.seqs(), [0, 1, 2, -2, 4])
        # The FEC packet itself is still decoded normally afterwards.
        self.assertIn((4).to_bytes(4, "big") + b"!", h.codec.decoded)

    def test_lost_packet_without_next_packet_uses_plc(self):
        h = JitterHarness()
        for seq in (0, 1, 10):
            h.send(seq, at=seq * 0.02)
        h.tick(0.30)
        self.assertEqual(h.codec.conceal_calls, 5)   # max_conceal, then skip
        self.assertEqual(h.codec.fec_calls, [])
        self.assertIn(-1, h.seqs())

    def test_duplicate_and_late_accounting(self):
        h = JitterHarness()
        h.send(0, at=0.0)
        h.send(0, at=0.005)                 # duplicate while still buffered
        h.flush()
        h.send(0, at=h.t)                   # now far too late
        stats = h.voice.stats()
        self.assertEqual(stats.frames_duplicate, 1)
        self.assertEqual(stats.frames_late, 1)
        self.assertEqual(h.seqs(), [0])

    def test_burst_loss_is_bounded_and_skips_ahead(self):
        h = JitterHarness()
        h.send(0, at=0.0)
        h.send(1, at=0.02)
        h.send(20, at=0.04)                 # 18-frame outage
        h.send(21, at=0.06)
        h.flush(1.0)
        h.flush(0.2)
        stats = h.voice.stats()
        self.assertEqual(stats.frames_concealed, 5)   # max_conceal
        self.assertEqual(stats.frames_skipped, 13)    # 7 -> 20
        self.assertEqual(h.seqs()[:2], [0, 1])
        self.assertIn(20, h.seqs())
        self.assertIn(21, h.seqs())

    def test_jitter_target_adapts_up_then_down(self):
        h = JitterHarness()
        t = 0.0
        for seq in range(200):
            delay = 0.04 if seq % 2 else 0.0
            h.send(seq, at=t + delay)
            t += 0.02
        high_target = h.voice.stats().jitter_target_ms
        high_delay = h.voice.stats().jitter_delay_ms
        self.assertGreater(high_target, 45.0)
        self.assertGreater(high_delay, 45.0)
        t += 1.0                             # idle: next spurt may re-converge
        for seq in range(200, 500):
            h.send(seq, at=t)
            t += 0.02
        h.flush()
        low_target = h.voice.stats().jitter_target_ms
        low_delay = h.voice.stats().jitter_delay_ms
        self.assertLess(low_target, high_target)
        self.assertLess(low_delay, high_delay)
        self.assertGreaterEqual(low_delay, 40.0)

    def test_clean_stream_no_regression(self):
        h = JitterHarness()
        for seq in range(300):
            h.send(seq, at=seq * 0.02)
        h.flush()
        self.assertEqual(h.seqs(), list(range(300)))
        stats = h.voice.stats()
        self.assertEqual(stats.frames_concealed, 0)
        self.assertEqual(stats.frames_fec, 0)
        self.assertEqual(stats.frames_late, 0)
        self.assertEqual(stats.frames_duplicate, 0)
        self.assertEqual(stats.frames_overflow, 0)
        self.assertLessEqual(stats.jitter_max_depth, 4)   # 40 ms target + slack

    def test_overflow_is_bounded(self):
        h = JitterHarness(jitter_max_packets=4)
        for seq in range(10):
            h.send(seq, at=0.0)
        stats = h.voice.stats()
        self.assertLessEqual(stats.jitter_max_depth, 4)
        self.assertGreaterEqual(stats.frames_overflow, 6)

    def test_sequence_wraparound(self):
        h = JitterHarness()
        start = 0xFFFFFFFE
        for index in range(4):
            h.send((start + index) & 0xFFFFFFFF, at=index * 0.02)
        h.flush()
        self.assertEqual(h.seqs(),
                         [0xFFFFFFFE, 0xFFFFFFFF, 0, 1])
        self.assertEqual(h.voice.stats().frames_late, 0)

    def test_streams_are_per_slot(self):
        h = JitterHarness()
        for index in range(5):
            h.send(index, at=index * 0.02, slot=1)
            h.send(100 + index, at=index * 0.02 + 0.001, slot=2)
        h.flush()
        self.assertEqual(h.voice.stats().jitter_streams, 2)
        seqs = h.seqs()
        self.assertEqual([s for s in seqs if s < 100], [0, 1, 2, 3, 4])
        self.assertEqual([s for s in seqs if s >= 100], [100, 101, 102, 103, 104])

    def test_malformed_payload_never_buffered(self):
        h = JitterHarness()
        self.assertEqual(h.voice.receive_packet(1, 0, b"", now=0.0), [])
        self.assertEqual(h.voice.receive_packet(1, 1, b"x" * 1501, now=0.0), [])
        self.assertEqual(h.voice.stats().frames_dropped, 2)
        self.assertEqual(h.voice.stats().jitter_streams, 0)

    def test_summary_exposes_jitter_and_concealment_counters(self):
        h = JitterHarness()
        h.send(0, at=0.0)
        h.send(1, at=0.02)
        h.send(4, at=0.04)                  # two holes, FEC from 4 for seq 2
        h.tick(0.12)
        text = h.voice.summary()
        self.assertIn("jbuf=", text)
        self.assertIn("fec:", text)
        self.assertIn("plc:", text)
        self.assertIn("target:", text)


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
    def test_real_opus_conceal_and_fec_decode(self):
        samples, _ = tone_frame(0.0)
        packet = self.codec.encode(samples)
        self.assertIsNotNone(packet)
        concealed = self.codec.conceal()
        self.assertIsNotNone(concealed)
        self.assertEqual(len(concealed), FRAME_SAMPLES)
        recovered = self.codec.decode_fec(packet)
        self.assertIsNotNone(recovered)
        self.assertEqual(len(recovered), FRAME_SAMPLES)
        # The FEC call must not consume the packet: it still decodes.
        self.assertEqual(len(self.codec.decode(packet)), FRAME_SAMPLES)

    @unittest.skipUnless(OpusCodec().available(), "libopus not present")
    def test_real_opus_receive_path_with_loss(self):
        voice = VoiceSession(VoiceMode.LISTEN, codec=self.codec)
        packets = {}
        phase = 0.0
        for seq in range(12):
            samples, phase = tone_frame(phase)
            packets[seq] = self.codec.encode(samples)
        played = []
        t = 0.0
        for seq in range(12):
            if seq == 4:                   # lost: no arrival at all
                continue
            t = seq * 0.02
            played.extend(voice.receive_packet(1, seq, packets[seq], now=t))
        for step in range(40):             # let the 50 ms helper timer run
            t += 0.05
            played.extend(pcm for _slot, pcm in voice.tick(t))
        self.assertEqual(len(played), 12)  # every slot, loss concealed
        for pcm in played:
            self.assertEqual(len(pcm), FRAME_SAMPLES)
        stats = voice.stats()
        self.assertEqual(stats.frames_received, 11)
        self.assertGreaterEqual(stats.frames_fec + stats.frames_concealed, 1)
        self.assertEqual(stats.frames_late, 0)
        self.assertEqual(stats.frames_duplicate, 0)

    @unittest.skipUnless(OpusCodec().available(), "libopus not present")
    def test_real_opus_clean_receive_path_matches_direct_decode(self):
        second = OpusCodec()
        self.addCleanup(second.close)
        source = []
        packets = []
        phase = 0.0
        for _seq in range(25):
            samples, phase = tone_frame(phase, freq=220.0)
            source.extend(samples)
            packets.append(self.codec.encode(samples))
        direct = []
        for packet in packets:
            direct.extend(second.decode(packet))
        voice = VoiceSession(VoiceMode.LISTEN, codec=self.codec)
        out = []
        t = 0.0
        for seq, packet in enumerate(packets):
            t = seq * 0.02
            out.extend(voice.receive_packet(1, seq, packet, now=t))
        for _step in range(20):
            t += 0.05
            out.extend(pcm for _slot, pcm in voice.tick(t))
        flat = [value for pcm in out for value in pcm]
        self.assertEqual(len(flat), len(source))
        # With no impairment the buffered path must reproduce the direct
        # arrival-order decode exactly (no drops, no FEC, no concealment).
        self.assertEqual(flat, direct)
        stats = voice.stats()
        self.assertEqual(stats.frames_concealed, 0)
        self.assertEqual(stats.frames_fec, 0)
        self.assertEqual(stats.frames_late, 0)
        self.assertEqual(stats.frames_duplicate, 0)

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
                         ["Good luck!", "Good game!", "Nice race!", "One more?"])
        self.assertEqual(cfg.voice_mode, "ptt")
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
        self.assertEqual(cfg.quick_phrases[1], "Good game!")  # default kept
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
            # is still decoded (counters) but never played.  The jitter buffer
            # releases frames on the helper timer, so pump `tick` a bit ahead.
            def pump(predicate):
                for _ in range(100):
                    core.tick(time.monotonic() + 0.1)
                    if predicate():
                        return True
                    time.sleep(0.02)
                return predicate()

            hub.on_voice(1, encode_mkxv(0, 1, b"FAKEOPUSxx"))
            self.assertTrue(pump(lambda: len(played) == 1))
            self.assertEqual(core.voice.stats().frames_played, 1)
            core.voice.set_mode(VoiceMode.OFF)
            hub.on_voice(1, encode_mkxv(1, 1, b"FAKEOPUSyy"))
            self.assertTrue(pump(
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
