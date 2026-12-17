"""Host voice transport state (fork parity E6): PTT / open mic / listen / off.

The guest has no voice protocol, so the host owns the whole path:

  capture (only while transmitting) -> 20 ms PCM s16 48 kHz mono ->
  Opus 24 kbit/s (in-band FEC, 10 % loss hint) ->
  UDP ``MKXV`` datagrams to each peer's voice port, or the same bytes inside
  the GN relay's ``VOICE`` tunnel (``agdx/world_gn.py``) ->
  per-sender adaptive jitter buffer (sequence-ordered playout) ->
  Opus decode (in-band FEC for a lost frame, PLC on true loss) ->
  playback (Qt sink in the overlay helper, or counter-only) -> dropped

Direct datagram (ours, not a guest or TeknoParrot packet)::

    magic "MKXV" (4) | version 1 (1) | seq u32 BE (4) | slot u8 (1) | Opus

Semantics ported from the main project's proven C++
``launcher/src/voice.{h,cpp}`` + ``overlay_main.cpp`` voice packet.

Privacy invariants, enforced here and asserted by the tests:

* nothing is recorded: this module has no file API and keeps no buffer
  beyond the current 20 ms frame and the decode scratch;
* the capture device must be opened only when ``wants_capture()`` is true
  (PTT held, or open mic, and not muted, and the helper window not in the
  background) -- the helper enforces that;
* ``encode_frame`` refuses to encode unless ``should_transmit()``;
* a received frame is decoded, played (if a sink exists) and dropped;
  counters are the only retained state.

Keys (defaults, all configurable in ``agdx/chatvoice.py``):
PTT key ``V`` while held; cycle key ``F3`` cycles
``ptt -> open -> listen -> off``; mute key ``F4`` toggles mute.

Opus is loaded lazily through ``ctypes`` (``libopus.so.0`` on Linux,
``opus.dll`` on Windows).  When no Opus library is present the session
reports ``available() == False`` and never transmits -- the chat/voice
overlay stays usable as text chat.  Tests may inject a fake codec object
with ``encode(samples) -> bytes`` / ``decode(packet) -> list[int]``.
"""
from __future__ import annotations

import ctypes
import enum
import math
import struct
import threading
import time
from dataclasses import dataclass

SAMPLE_RATE = 48000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 960
BITRATE = 24000
MAX_PACKET = 1500
ENCODE_BUFFER = 512

# Adaptive jitter buffer defaults (per sender stream).  The target playout
# delay is ``margin + gain * observed jitter`` clamped to [min, max]; memory is
# bounded by ``max_packets`` frames and ``max_streams`` senders.
JB_MIN_DELAY_MS = 40.0
JB_MAX_DELAY_MS = 200.0
JB_MAX_PACKETS = 16
JB_MAX_STREAMS = 8
JB_JITTER_GAIN = 2.0
JB_MARGIN_MS = 20.0
JB_MAX_CONCEAL = 5        # 100 ms of PLC before skipping ahead
JB_RESET_GAP = 100        # sequence jump treated as a stream restart
JB_IDLE_RESET_S = 0.25    # silence longer than this starts a new talk spurt
JB_JITTER_ALPHA = 1.0 / 16.0
JB_SHRINK_AFTER = 50      # frames without a hole before reducing delay
JB_SHRINK_STEP_MS = 20.0

MKXV_MAGIC = b"MKXV"
MKXV_VERSION = 1
MKXV_HEADER = struct.Struct("!4sBIB")  # magic, version, seq, slot

_OPUS_APPLICATION_VOIP = 2048
_OPUS_SET_BITRATE = 4002
_OPUS_SET_INBAND_FEC = 4012
_OPUS_SET_PACKET_LOSS_PERC = 4014

_LIBRARY_NAMES = ("libopus.so.0", "libopus.so", "libopus.dylib",
                  "opus.dll", "libopus.dll")


class VoiceMode(enum.Enum):
    OFF = "off"
    LISTEN = "listen"
    PUSH_TO_TALK = "ptt"
    OPEN = "open"


def voice_mode_name(mode: VoiceMode) -> str:
    return mode.value


def voice_mode_from_name(name: str) -> VoiceMode:
    """Like the proven C++ helper: unknown/empty names fall back to Off.
    (The INI parser in ``chatvoice`` is stricter and rejects bad values.)"""
    text = str(name or "").strip().lower()
    if text == "listen":
        return VoiceMode.LISTEN
    if text in ("ptt", "push-to-talk"):
        return VoiceMode.PUSH_TO_TALK
    if text in ("open", "open-mic"):
        return VoiceMode.OPEN
    return VoiceMode.OFF


# -- MKXV datagrams ---------------------------------------------------------


def encode_mkxv(seq: int, slot: int, payload: bytes) -> bytes:
    if not 0 <= int(slot) <= 0xFF:
        raise ValueError("voice slot out of range")
    if not payload:
        raise ValueError("voice payload must not be empty")
    return MKXV_HEADER.pack(MKXV_MAGIC, MKXV_VERSION,
                            int(seq) & 0xFFFFFFFF, int(slot)) + bytes(payload)


def parse_mkxv(data: bytes) -> tuple[int, int, bytes]:
    """Return ``(seq, slot, opus_packet)``; raise ``ValueError`` if malformed."""
    if len(data) <= MKXV_HEADER.size:
        raise ValueError("short MKXV datagram")
    magic, version, seq, slot = MKXV_HEADER.unpack_from(data, 0)
    if magic != MKXV_MAGIC or version != MKXV_VERSION:
        raise ValueError("bad MKXV magic/version")
    return seq, slot, bytes(data[MKXV_HEADER.size:])


# -- Opus backend (ctypes, optional) ----------------------------------------


class OpusCodec:
    """Thin ctypes wrapper over libopus.  ``available`` is False when the
    library or its encoder/decoder cannot be created."""

    def __init__(self):
        self.available_flag = False
        self.error = ""
        self._lib = None
        self._encoder = None
        self._decoder = None
        self._load()

    def _load(self) -> None:
        lib = None
        errors = []
        for name in _LIBRARY_NAMES:
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError as exc:
                errors.append(f"{name}: {exc}")
        if lib is None:
            self.error = "libopus not found (" + "; ".join(errors[:2]) + ")"
            return
        self._lib = lib
        lib.opus_encoder_create.restype = ctypes.c_void_p
        lib.opus_encoder_create.argtypes = [ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int)]
        lib.opus_decoder_create.restype = ctypes.c_void_p
        lib.opus_decoder_create.argtypes = [ctypes.c_int, ctypes.c_int,
                                            ctypes.POINTER(ctypes.c_int)]
        lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]
        lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
        lib.opus_encode.restype = ctypes.c_int
        lib.opus_encode.argtypes = [ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_int16),
                                    ctypes.c_int, ctypes.POINTER(ctypes.c_ubyte),
                                    ctypes.c_int32]
        lib.opus_decode.restype = ctypes.c_int
        lib.opus_decode.argtypes = [ctypes.c_void_p,
                                    ctypes.POINTER(ctypes.c_ubyte),
                                    ctypes.c_int32,
                                    ctypes.POINTER(ctypes.c_int16),
                                    ctypes.c_int, ctypes.c_int]
        lib.opus_encoder_ctl.restype = ctypes.c_int
        lib.opus_strerror.restype = ctypes.c_char_p
        lib.opus_strerror.argtypes = [ctypes.c_int]

        err = ctypes.c_int(0)
        encoder = lib.opus_encoder_create(SAMPLE_RATE, 1,
                                          _OPUS_APPLICATION_VOIP,
                                          ctypes.byref(err))
        if not encoder or err.value != 0:
            self.error = "encoder: " + self._strerror(err.value)
            return
        lib.opus_encoder_ctl(ctypes.c_void_p(encoder),
                             _OPUS_SET_BITRATE, BITRATE)
        lib.opus_encoder_ctl(ctypes.c_void_p(encoder),
                             _OPUS_SET_INBAND_FEC, 1)
        lib.opus_encoder_ctl(ctypes.c_void_p(encoder),
                             _OPUS_SET_PACKET_LOSS_PERC, 10)
        decoder = lib.opus_decoder_create(SAMPLE_RATE, 1, ctypes.byref(err))
        if not decoder or err.value != 0:
            self.error = "decoder: " + self._strerror(err.value)
            lib.opus_encoder_destroy(ctypes.c_void_p(encoder))
            return
        self._encoder = ctypes.c_void_p(encoder)
        self._decoder = ctypes.c_void_p(decoder)
        self.available_flag = True

    def _strerror(self, code: int) -> str:
        try:
            raw = self._lib.opus_strerror(code)
            return raw.decode("utf-8", "replace") if raw else str(code)
        except Exception:
            return str(code)

    def available(self) -> bool:
        return self.available_flag

    def encode(self, samples) -> bytes | None:
        if not self.available_flag:
            return None
        buf = (ctypes.c_int16 * len(samples))(*samples)
        out = (ctypes.c_ubyte * ENCODE_BUFFER)()
        n = self._lib.opus_encode(self._encoder, buf, len(samples),
                                  out, ENCODE_BUFFER)
        if n <= 0:
            raise ValueError("encode: " + self._strerror(n))
        return bytes(out[:n])

    def _decode(self, packet: bytes | None, *, fec: bool) -> list[int] | None:
        if not self.available_flag:
            return None
        if packet:
            buf = (ctypes.c_ubyte * len(packet))(*packet)
            data, length = buf, len(packet)
        else:
            data, length = None, 0          # NULL: packet-loss concealment
        out = (ctypes.c_int16 * FRAME_SAMPLES)()
        n = self._lib.opus_decode(self._decoder, data, length,
                                  out, FRAME_SAMPLES, 1 if fec else 0)
        if n <= 0:
            raise ValueError("decode: " + self._strerror(n))
        return list(out[:n])

    def decode(self, packet: bytes) -> list[int] | None:
        return self._decode(packet, fec=False)

    def decode_fec(self, packet: bytes) -> list[int] | None:
        """Decode the in-band FEC copy of the *previous* frame carried by
        ``packet``; the caller must still decode ``packet`` normally after."""
        return self._decode(packet, fec=True)

    def conceal(self) -> list[int] | None:
        """Packet-loss concealment: let the decoder extrapolate one frame."""
        return self._decode(None, fec=False)

    def close(self) -> None:
        if self._lib is not None and self._encoder:
            self._lib.opus_encoder_destroy(self._encoder)
            self._encoder = None
        if self._lib is not None and self._decoder:
            self._lib.opus_decoder_destroy(self._decoder)
            self._decoder = None
        self.available_flag = False


def _rms(samples) -> float:
    if not samples:
        return 0.0
    total = 0.0
    for value in samples:
        normalized = value / 32768.0
        total += normalized * normalized
    return math.sqrt(total / len(samples))


def tone_frame(phase: float, count: int = FRAME_SAMPLES,
               amplitude: float = 1000.0, freq: float = 440.0):
    """Deterministic synthetic capture for loopback/tests: a 440 Hz tone at
    amplitude 1000/32768 (expected RMS ~0.0216), phase carried across frames
    exactly like the proven C++ tone generator."""
    samples = []
    step = 2.0 * math.pi * freq / SAMPLE_RATE
    for _ in range(count):
        samples.append(int(amplitude * math.sin(phase)))
        phase += step
        if phase > 2.0 * math.pi:
            phase -= 2.0 * math.pi
    return samples, phase


# -- adaptive jitter buffer --------------------------------------------------

_SEQ_MOD = 0x100000000
_SEQ_HALF = 0x80000000


def seq_distance(a: int, b: int) -> int:
    """Signed 32-bit sequence distance ``a - b`` (wrap-aware)."""
    d = (int(a) - int(b)) % _SEQ_MOD
    return d - _SEQ_MOD if d >= _SEQ_HALF else d


@dataclass
class JitterStats:
    packets: int = 0       # accepted into the buffer
    played: int = 0        # frames released from real packets
    concealed: int = 0     # hole frames synthesized by PLC
    fec: int = 0           # hole frames recovered from the next packet's FEC
    late: int = 0          # arrived after their playout slot had passed
    duplicate: int = 0
    overflow: int = 0      # dropped because the buffer was full
    skipped: int = 0       # sequence numbers abandoned on a long gap
    resets: int = 0        # stream restarts (idle gap / huge sequence jump)
    expanded: int = 0      # mid-spurt delay increases
    contracted: int = 0    # mid-spurt delay decreases
    depth: int = 0
    max_depth: int = 0
    jitter_ms: float = 0.0
    target_ms: float = 0.0
    delay_ms: float = 0.0


@dataclass
class PlayoutFrame:
    """One 20 ms slot released by the jitter buffer.

    ``packet`` is the Opus payload to decode normally.  On a hole it is None:
    ``fec_packet`` carries the next packet when it is buffered (its in-band FEC
    can reconstruct the missing frame, and it must still be decoded normally
    afterwards); otherwise the decoder should run packet-loss concealment.
    """
    seq: int
    packet: bytes | None = None
    fec_packet: bytes | None = None


class JitterBuffer:
    """Bounded adaptive jitter buffer for one sender's Opus stream.

    Packets are stored by 32-bit sequence number and released for playout on a
    sequence-ordered clock.  The target playout delay tracks the observed
    arrival jitter (EWMA of |arrival - expected arrival|)::

        target = margin + gain * jitter,  clamped to [min_delay, max_delay]

    Within a talk spurt the applied delay only grows (shrinking immediately
    would cut audio); it shrinks one frame at a time after a hole-free stretch,
    and re-converges at the next spurt.  A hole with later packets buffered is
    released as a concealment slot (FEC lookahead or PLC); after
    ``max_conceal`` consecutive holes the buffer skips to the next buffered
    packet.  Memory is bounded by ``max_packets``: a full buffer drops its
    oldest frame and advances playout instead of growing without limit.
    """

    def __init__(self, *, frame_ms: int = FRAME_MS,
                 min_delay_ms: float = JB_MIN_DELAY_MS,
                 max_delay_ms: float = JB_MAX_DELAY_MS,
                 max_packets: int = JB_MAX_PACKETS,
                 jitter_gain: float = JB_JITTER_GAIN,
                 margin_ms: float = JB_MARGIN_MS,
                 max_conceal: int = JB_MAX_CONCEAL,
                 reset_gap: int = JB_RESET_GAP,
                 idle_reset_s: float = JB_IDLE_RESET_S,
                 jitter_alpha: float = JB_JITTER_ALPHA,
                 shrink_after: int = JB_SHRINK_AFTER,
                 shrink_step_ms: float = JB_SHRINK_STEP_MS):
        self.frame_ms = int(frame_ms)
        self.frame_s = self.frame_ms / 1000.0
        self.min_delay_ms = float(min_delay_ms)
        self.max_delay_ms = max(self.min_delay_ms, float(max_delay_ms))
        self.max_packets = max(1, int(max_packets))
        self.jitter_gain = float(jitter_gain)
        self.margin_ms = float(margin_ms)
        self.max_conceal = max(0, int(max_conceal))
        self.reset_gap = max(1, int(reset_gap))
        self.idle_reset_s = float(idle_reset_s)
        self.jitter_alpha = float(jitter_alpha)
        self.shrink_after = max(1, int(shrink_after))
        self.shrink_step_ms = float(shrink_step_ms)
        self.stats = JitterStats()
        self.last_arrival = 0.0
        self._packets: dict[int, bytes] = {}
        self._next: int | None = None
        self._origin_seq = 0
        self._origin_time = 0.0
        self._last_seq: int | None = None
        self._last_arrival: float | None = None
        self._jitter_ms = 0.0
        self._target_ms = self.min_delay_ms
        self._delay_ms = self.min_delay_ms
        self._conceal_run = 0
        self._frames_since_hole = 0
        self._emitted = 0

    # -- clock / delay ------------------------------------------------------

    def _due(self, seq: int) -> float:
        return (self._origin_time
                + seq_distance(seq, self._origin_seq) * self.frame_s)

    def _sync_stats(self) -> None:
        self.stats.jitter_ms = round(self._jitter_ms, 2)
        self.stats.target_ms = round(self._target_ms, 2)
        self.stats.delay_ms = round(self._delay_ms, 2)

    def _update_target(self) -> None:
        self._target_ms = min(
            self.max_delay_ms,
            max(self.min_delay_ms,
                self.margin_ms + self.jitter_gain * self._jitter_ms))
        self._sync_stats()

    def _note_deviation(self, dev_s: float) -> None:
        dev_ms = min(abs(dev_s) * 1000.0, 250.0)
        self._jitter_ms += self.jitter_alpha * (dev_ms - self._jitter_ms)

    # -- stream lifecycle ----------------------------------------------------

    def _anchor(self, seq: int, now: float, *, restart: bool) -> None:
        if restart:
            self._packets.clear()
            self.stats.resets += 1
            self.stats.depth = 0
            self._delay_ms = self._target_ms   # a spurt may re-converge
        self._next = seq
        self._origin_seq = seq
        self._origin_time = now + self._delay_ms / 1000.0
        self._last_seq = seq
        self._last_arrival = now
        self._conceal_run = 0
        self._frames_since_hole = 0
        self._emitted = 0
        self._sync_stats()

    # -- arrival path --------------------------------------------------------

    def push(self, seq: int, payload: bytes, now: float) -> None:
        seq &= 0xFFFFFFFF
        now = float(now)
        self.last_arrival = now
        if self._next is None:
            self._anchor(seq, now, restart=False)
            self._insert(seq, payload)
            return
        if seq_distance(seq, self._next) < 0:
            back = seq_distance(self._next, seq)
            if self._emitted == 0 and back <= self.max_conceal:
                # Reordering during the pre-roll: the older frame arrived
                # first, so extend the stream backwards without replaying.
                self._next = seq
                self._origin_seq = seq
                self._origin_time -= back * self.frame_s
            else:
                self.stats.late += 1
                return
        elif seq in self._packets:
            self.stats.duplicate += 1
            return
        elif self._last_arrival is not None \
                and now - self._last_arrival > self.idle_reset_s:
            self._anchor(seq, now, restart=True)       # new talk spurt
        elif seq_distance(seq, self._next) > self.reset_gap:
            # sender restart / long outage
            self._anchor(seq, now, restart=True)
        self._track_jitter(seq, now)
        self._update_target()
        if self._target_ms > self._delay_ms + 5.0:
            self._origin_time += (self._target_ms - self._delay_ms) / 1000.0
            self._delay_ms = self._target_ms
            self.stats.expanded += 1
            self._sync_stats()
        self._insert(seq, payload)

    def _track_jitter(self, seq: int, now: float) -> None:
        last_seq, last_arrival = self._last_seq, self._last_arrival
        if last_seq is None or last_arrival is None:
            return
        delta = seq_distance(seq, last_seq)
        if abs(delta) > self.reset_gap:
            return
        self._note_deviation(now - (last_arrival + delta * self.frame_s))
        if delta > 0:                    # keep the reference at the newest seq
            self._last_seq = seq
            self._last_arrival = now

    def _insert(self, seq: int, payload: bytes) -> None:
        self._packets[seq] = payload
        self.stats.packets += 1
        while len(self._packets) > self.max_packets:
            oldest = min(self._packets,
                         key=lambda s: seq_distance(s, self._next))
            del self._packets[oldest]
            self.stats.overflow += 1
            if oldest == self._next:
                self._next = (self._next + 1) & 0xFFFFFFFF
                self.stats.skipped += 1
        self.stats.depth = len(self._packets)
        self.stats.max_depth = max(self.stats.max_depth, self.stats.depth)

    # -- playout path --------------------------------------------------------

    def pop_due(self, now: float) -> list[PlayoutFrame]:
        now = float(now)
        out: list[PlayoutFrame] = []
        if self._next is None:
            return out
        while now + 1e-9 >= self._due(self._next):
            if self._next in self._packets:
                out.append(PlayoutFrame(self._next,
                                        packet=self._packets.pop(self._next)))
                self.stats.played += 1
                self._conceal_run = 0
                self._frames_since_hole += 1
                self._emitted += 1
                self._next = (self._next + 1) & 0xFFFFFFFF
                continue
            if not self._packets:
                break
            if self._conceal_run >= self.max_conceal:
                lowest = min(self._packets,
                             key=lambda s: seq_distance(s, self._next))
                self.stats.skipped += seq_distance(lowest, self._next)
                self._next = lowest
                self._origin_seq = lowest
                self._origin_time = now + self._delay_ms / 1000.0
                self._conceal_run = 0
                continue
            nxt = (self._next + 1) & 0xFFFFFFFF
            out.append(PlayoutFrame(self._next,
                                    fec_packet=self._packets.get(nxt)))
            self._conceal_run += 1
            self._frames_since_hole = 0
            self._emitted += 1
            self._next = (self._next + 1) & 0xFFFFFFFF
        self._maybe_shrink()
        self.stats.depth = len(self._packets)
        return out

    def _maybe_shrink(self) -> None:
        if self._delay_ms <= self._target_ms + 10.0 \
                or self._frames_since_hole < self.shrink_after:
            return
        step = min(self.shrink_step_ms, self._delay_ms - self._target_ms)
        self._delay_ms -= step
        self._origin_time -= step / 1000.0
        self._frames_since_hole = 0
        self.stats.contracted += 1
        self._sync_stats()


def merge_jitter_stats(total: JitterStats, part: JitterStats) -> None:
    """Fold ``part``'s counters into ``total`` (gauges stay per stream)."""
    for name in ("packets", "played", "concealed", "fec", "late", "duplicate",
                 "overflow", "skipped", "resets", "expanded", "contracted"):
        setattr(total, name, getattr(total, name) + getattr(part, name))
    total.max_depth = max(total.max_depth, part.max_depth)


@dataclass
class VoiceStats:
    frames_captured: int = 0
    frames_encoded: int = 0
    frames_sent: int = 0
    frames_received: int = 0
    frames_decoded: int = 0
    frames_played: int = 0
    frames_dropped: int = 0
    bytes_sent: int = 0
    bytes_received: int = 0
    last_rms: float = 0.0
    peak_rms: float = 0.0
    last_error: str = ""
    # Jitter-buffer / concealment counters (aggregated over sender streams).
    frames_fec: int = 0
    frames_concealed: int = 0
    frames_late: int = 0
    frames_duplicate: int = 0
    frames_overflow: int = 0
    frames_skipped: int = 0
    jitter_ms: float = 0.0
    jitter_target_ms: float = 0.0
    jitter_delay_ms: float = 0.0
    jitter_depth: int = 0
    jitter_max_depth: int = 0
    jitter_streams: int = 0


class VoiceSession:
    """Mode gating + codec + counters.  No device, socket or file I/O."""

    def __init__(self, mode: VoiceMode = VoiceMode.OFF, codec=None, *,
                 ptt_key: str = "V", cycle_key: str = "F3",
                 mute_key: str = "F4", jitter_buffer: bool = True,
                 jitter_min_delay_ms: float = JB_MIN_DELAY_MS,
                 jitter_max_delay_ms: float = JB_MAX_DELAY_MS,
                 jitter_max_packets: int = JB_MAX_PACKETS,
                 jitter_max_streams: int = JB_MAX_STREAMS):
        self._codec = codec if codec is not None else OpusCodec()
        self._own_codec = codec is None
        self._mode = mode
        self._ptt_held = False
        self._muted = False
        self._background = False
        self._ptt_key = (ptt_key or "V").upper()
        self._cycle_key = (cycle_key or "F3").upper()
        self._mute_key = (mute_key or "F4").upper()
        self._stats = VoiceStats()
        self._jitter_enabled = bool(jitter_buffer)
        self._jitter_min_delay_ms = float(jitter_min_delay_ms)
        self._jitter_max_delay_ms = float(jitter_max_delay_ms)
        self._jitter_max_packets = max(1, int(jitter_max_packets))
        self._jitter_max_streams = max(1, int(jitter_max_streams))
        self._streams: dict[int, JitterBuffer] = {}
        self._retired_jitter = JitterStats()
        self._rx_lock = threading.Lock()

    # -- codec --------------------------------------------------------------

    def available(self) -> bool:
        return bool(self._codec is not None
                    and getattr(self._codec, "available_flag",
                                self._codec.available()
                                if hasattr(self._codec, "available") else True))

    def codec_error(self) -> str:
        return getattr(self._codec, "error", "") or ""

    def close(self) -> None:
        if self._own_codec and hasattr(self._codec, "close"):
            self._codec.close()

    # -- mode / keys ----------------------------------------------------------

    def set_mode(self, mode: VoiceMode) -> None:
        self._mode = mode
        if mode in (VoiceMode.OFF, VoiceMode.LISTEN):
            self._ptt_held = False

    def mode(self) -> VoiceMode:
        return self._mode

    def key_down(self, raw: str) -> bool:
        token = str(raw or "").upper()
        if token == self._ptt_key:
            self._ptt_held = True
            return True
        if token == self._mute_key:
            self._muted = not self._muted
            return True
        if token == self._cycle_key:
            self.set_mode({
                VoiceMode.OFF: VoiceMode.PUSH_TO_TALK,
                VoiceMode.PUSH_TO_TALK: VoiceMode.OPEN,
                VoiceMode.OPEN: VoiceMode.LISTEN,
                VoiceMode.LISTEN: VoiceMode.OFF,
            }[self._mode])
            return True
        return False

    def release_ptt(self) -> bool:
        """Drop a held PTT (focus loss / window close safety net)."""
        if not self._ptt_held:
            return False
        self._ptt_held = False
        return True

    def set_background(self, background: bool) -> bool:
        """Mark the helper window unfocused / hidden / minimised.

        While backgrounded nothing transmits: open-mic capture stops (the
        microphone is released by the helper) and a held PTT is dropped,
        because its release may have gone to another window.  Returning to
        the foreground only re-enables open-mic capture -- PTT stays
        released until the key is pressed again (no stuck PTT).  Returns
        True when the flag changed.
        """
        background = bool(background)
        if background == self._background:
            return False
        self._background = background
        if background:
            self._ptt_held = False
        return True

    def in_background(self) -> bool:
        return self._background

    def key_up(self, raw: str) -> bool:
        if str(raw or "").upper() == self._ptt_key:
            self._ptt_held = False
            return True
        return False

    def ptt_held(self) -> bool:
        return self._ptt_held

    def muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    def wants_capture(self) -> bool:
        return self.should_transmit()

    def wants_playback(self) -> bool:
        return self._mode != VoiceMode.OFF

    def should_transmit(self) -> bool:
        if self._background or self._muted or not self.available():
            return False
        if self._mode == VoiceMode.OPEN:
            return True
        if self._mode == VoiceMode.PUSH_TO_TALK:
            return self._ptt_held
        return False

    # -- codec frame path -------------------------------------------------------

    def encode_frame(self, samples) -> bytes | None:
        """Encode one captured 20 ms frame.  Returns the Opus packet, or None
        when transmission is gated off (the privacy invariant: no packet may
        be produced while off/listen/PTT-up/muted)."""
        if samples is None or len(samples) != FRAME_SAMPLES \
                or not self.should_transmit():
            return None
        self.note_captured()
        self._stats.last_rms = _rms(samples)
        self._stats.peak_rms = max(self._stats.peak_rms, self._stats.last_rms)
        try:
            packet = self._codec.encode(list(samples))
        except Exception as exc:  # codec errors drop the frame, never crash
            self.note_dropped(f"encode: {exc}")
            return None
        if not packet:
            self.note_dropped("encode")
            return None
        self._stats.frames_encoded += 1
        return bytes(packet)

    def _decode_payload(self, data: bytes) -> list[int] | None:
        try:
            pcm = self._codec.decode(bytes(data))
        except Exception as exc:  # codec errors drop the frame, never crash
            self.note_dropped(f"decode: {exc}")
            return None
        if not pcm:
            self.note_dropped("decode")
            return None
        self._stats.frames_decoded += 1
        self._note_pcm(pcm)
        return list(pcm)

    def decode_packet(self, data: bytes | None) -> list[int] | None:
        """Decode one received Opus packet to PCM samples (immediate path,
        no jitter buffering).  Malformed or oversized packets are counted
        dropped and return None."""
        if not data or len(data) > MAX_PACKET:
            self.note_dropped("malformed")
            return None
        self._stats.frames_received += 1
        self._stats.bytes_received += len(data)
        return self._decode_payload(bytes(data))

    def _note_pcm(self, pcm) -> None:
        self._stats.last_rms = _rms(pcm)
        self._stats.peak_rms = max(self._stats.peak_rms, self._stats.last_rms)

    def _stream_for(self, slot: int) -> JitterBuffer:
        jb = self._streams.get(slot)
        if jb is not None:
            return jb
        if len(self._streams) >= self._jitter_max_streams:
            oldest = min(self._streams,
                         key=lambda s: self._streams[s].last_arrival)
            merge_jitter_stats(self._retired_jitter,
                               self._streams.pop(oldest).stats)
        jb = JitterBuffer(min_delay_ms=self._jitter_min_delay_ms,
                          max_delay_ms=self._jitter_max_delay_ms,
                          max_packets=self._jitter_max_packets)
        self._streams[slot] = jb
        return jb

    def _drain_locked(self, jb: JitterBuffer, now: float) -> list[list[int]]:
        frames: list[list[int]] = []
        for item in jb.pop_due(now):
            if item.packet is not None:
                pcm = self._decode_payload(item.packet)
            else:
                pcm = self._conceal(item, jb)
            if pcm is not None:
                frames.append(pcm)
        return frames

    def _conceal(self, item: PlayoutFrame,
                 jb: JitterBuffer) -> list[int] | None:
        """Recover a hole: in-band FEC from the next packet when it is
        buffered, otherwise decoder PLC.  Returns the PCM or None.

        libopus does not expose whether a packet actually carries FEC data:
        with the flag set and none present it falls back to PLC itself, so
        ``frames_fec`` counts the FEC path whenever the next packet was used.
        """
        pcm = None
        decode_fec = getattr(self._codec, "decode_fec", None)
        if item.fec_packet is not None and decode_fec is not None:
            try:
                pcm = decode_fec(item.fec_packet)
            except Exception as exc:  # noqa: BLE001 - never kill the stream
                self.note_dropped(f"fec: {exc}")
            if pcm:
                jb.stats.fec += 1
        if pcm is None:
            conceal = getattr(self._codec, "conceal", None)
            if conceal is not None:
                try:
                    pcm = conceal()
                except Exception as exc:  # noqa: BLE001
                    self.note_dropped(f"plc: {exc}")
                if pcm:
                    jb.stats.concealed += 1
        if pcm is None:
            self.note_dropped("lost")
            return None
        self._note_pcm(pcm)
        return list(pcm)

    def receive_packet(self, slot: int, seq: int, data: bytes,
                       now: float | None = None) -> list[list[int]]:
        """Feed one received Opus payload (with its wire sequence number)
        through the per-sender jitter buffer and return the PCM frames due
        for playout now -- possibly none, or several after a stall."""
        now = time.monotonic() if now is None else float(now)
        if not data or len(data) > MAX_PACKET:
            self.note_dropped("malformed")
            return []
        self._stats.frames_received += 1
        self._stats.bytes_received += len(data)
        if not self._jitter_enabled:
            pcm = self._decode_payload(bytes(data))
            return [pcm] if pcm is not None else []
        with self._rx_lock:
            jb = self._stream_for(int(slot))
            jb.push(int(seq) & 0xFFFFFFFF, bytes(data), now)
            frames = self._drain_locked(jb, now)
            self._absorb_jitter_stats()
            return frames

    def tick(self, now: float | None = None) -> list[tuple[int, list[int]]]:
        """Release due frames without a new arrival (the helper's timer).
        Returns ``(slot, pcm)`` pairs in playout order."""
        now = time.monotonic() if now is None else float(now)
        if not self._jitter_enabled:
            return []
        out: list[tuple[int, list[int]]] = []
        with self._rx_lock:
            for slot, jb in self._streams.items():
                for pcm in self._drain_locked(jb, now):
                    out.append((int(slot), pcm))
            self._absorb_jitter_stats()
        return out

    def _absorb_jitter_stats(self) -> None:
        total = JitterStats()
        merge_jitter_stats(total, self._retired_jitter)
        for jb in self._streams.values():
            merge_jitter_stats(total, jb.stats)
        gauges = [jb.stats for jb in self._streams.values()]
        s = self._stats
        s.frames_fec = total.fec
        s.frames_concealed = total.concealed
        s.frames_late = total.late
        s.frames_duplicate = total.duplicate
        s.frames_overflow = total.overflow
        s.frames_skipped = total.skipped
        s.jitter_ms = max((g.jitter_ms for g in gauges), default=0.0)
        s.jitter_target_ms = max((g.target_ms for g in gauges), default=0.0)
        s.jitter_delay_ms = max((g.delay_ms for g in gauges), default=0.0)
        s.jitter_depth = max((g.depth for g in gauges), default=0)
        s.jitter_max_depth = total.max_depth
        s.jitter_streams = len(self._streams)

    # -- counters ------------------------------------------------------------

    def note_captured(self) -> None:
        self._stats.frames_captured += 1

    def note_sent(self, nbytes: int) -> None:
        self._stats.frames_sent += 1
        self._stats.bytes_sent += int(nbytes)

    def note_played(self) -> None:
        self._stats.frames_played += 1

    def note_dropped(self, why: str = "") -> None:
        self._stats.frames_dropped += 1
        if why:
            self._stats.last_error = why

    def stats(self) -> VoiceStats:
        return self._stats

    def summary(self) -> str:
        s = self._stats
        return ("mode=%s ptt=%s muted=%s bg=%s tx=%s captured=%d encoded=%d "
                "sent=%d received=%d decoded=%d played=%d dropped=%d "
                "rms=%.4f peak_rms=%.4f jbuf=late:%d dup:%d overflow:%d "
                "skipped:%d fec:%d plc:%d depth:%d/%d delay:%.0fms "
                "target:%.0fms streams:%d" % (
                    voice_mode_name(self._mode),
                    "held" if self._ptt_held else "up",
                    "on" if self._muted else "off",
                    "on" if self._background else "off",
                    "on" if self.should_transmit() else "off",
                    s.frames_captured, s.frames_encoded, s.frames_sent,
                    s.frames_received, s.frames_decoded, s.frames_played,
                    s.frames_dropped, s.last_rms, s.peak_rms,
                    s.frames_late, s.frames_duplicate, s.frames_overflow,
                    s.frames_skipped, s.frames_fec, s.frames_concealed,
                    s.jitter_depth, s.jitter_max_depth, s.jitter_delay_ms,
                    s.jitter_target_ms, s.jitter_streams))
