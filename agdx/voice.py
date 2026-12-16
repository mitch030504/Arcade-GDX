"""Host voice transport state (fork parity E6): PTT / open mic / listen / off.

The guest has no voice protocol, so the host owns the whole path:

  capture (only while transmitting) -> 20 ms PCM s16 48 kHz mono ->
  Opus 24 kbit/s (in-band FEC, 10 % loss hint) ->
  UDP ``MKXV`` datagrams to each peer's voice port, or the same bytes inside
  the GN relay's ``VOICE`` tunnel (``agdx/world_gn.py``) ->
  Opus decode -> playback (Qt sink in the overlay helper, or counter-only)
  -> dropped

Direct datagram (ours, not a guest or TeknoParrot packet)::

    magic "MKXV" (4) | version 1 (1) | seq u32 BE (4) | slot u8 (1) | Opus

Semantics ported from the main project's proven C++
``launcher/src/voice.{h,cpp}`` + ``overlay_main.cpp`` voice packet.

Privacy invariants, enforced here and asserted by the tests:

* nothing is recorded: this module has no file API and keeps no buffer
  beyond the current 20 ms frame and the decode scratch;
* the capture device must be opened only when ``wants_capture()`` is true
  (PTT held, or open mic, and not muted) -- the helper enforces that;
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
from dataclasses import dataclass

SAMPLE_RATE = 48000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 960
BITRATE = 24000
MAX_PACKET = 1500
ENCODE_BUFFER = 512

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

    def decode(self, packet: bytes) -> list[int] | None:
        if not self.available_flag:
            return None
        buf = (ctypes.c_ubyte * len(packet))(*packet)
        out = (ctypes.c_int16 * FRAME_SAMPLES)()
        n = self._lib.opus_decode(self._decoder, buf, len(packet),
                                  out, FRAME_SAMPLES, 0)
        if n <= 0:
            raise ValueError("decode: " + self._strerror(n))
        return list(out[:n])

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


class VoiceSession:
    """Mode gating + codec + counters.  No device, socket or file I/O."""

    def __init__(self, mode: VoiceMode = VoiceMode.OFF, codec=None, *,
                 ptt_key: str = "V", cycle_key: str = "F3",
                 mute_key: str = "F4"):
        self._codec = codec if codec is not None else OpusCodec()
        self._own_codec = codec is None
        self._mode = mode
        self._ptt_held = False
        self._muted = False
        self._ptt_key = (ptt_key or "V").upper()
        self._cycle_key = (cycle_key or "F3").upper()
        self._mute_key = (mute_key or "F4").upper()
        self._stats = VoiceStats()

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
        if self._muted or not self.available():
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

    def decode_packet(self, data: bytes | None) -> list[int] | None:
        """Decode one received Opus packet to PCM samples.  Malformed or
        oversized packets are counted dropped and return None."""
        if not data or len(data) > MAX_PACKET:
            self.note_dropped("malformed")
            return None
        self._stats.frames_received += 1
        self._stats.bytes_received += len(data)
        try:
            pcm = self._codec.decode(bytes(data))
        except Exception as exc:
            self.note_dropped(f"decode: {exc}")
            return None
        if not pcm:
            self.note_dropped("decode")
            return None
        self._stats.frames_decoded += 1
        self._stats.last_rms = _rms(pcm)
        self._stats.peak_rms = max(self._stats.peak_rms, self._stats.last_rms)
        return list(pcm)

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
        return ("mode=%s ptt=%s muted=%s tx=%s captured=%d encoded=%d "
                "sent=%d received=%d decoded=%d played=%d dropped=%d "
                "rms=%.4f peak_rms=%.4f" % (
                    voice_mode_name(self._mode),
                    "held" if self._ptt_held else "up",
                    "on" if self._muted else "off",
                    "on" if self.should_transmit() else "off",
                    s.frames_captured, s.frames_encoded, s.frames_sent,
                    s.frames_received, s.frames_decoded, s.frames_played,
                    s.frames_dropped, s.last_rms, s.peak_rms))
