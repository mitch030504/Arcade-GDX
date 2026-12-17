"""Host text-chat overlay + voice transport for the online room plane (E5/E6).

Independent counterpart only: no Namco All.Net, no AMAuthd, no TeknoParrot
account/chat/voice protocol, and **no guest protocol** -- the guest binary has
no chat or voice channel at all, so both live on the host beside the game:

* text chat rides the room authority's bounded, in-memory log
  (``agdx/world_gn.py`` ops ``chat`` / ``chat-history``; 200 lines, 512 chars,
  idempotent by ``client_message_id``, sender name = card-profile display
  name).  Only a connected room member can send or read.
* voice rides ``MKXV`` UDP datagrams (``agdx/voice.py``: Opus, 20 ms frames)
  either directly to each peer's advertised ``voice_port`` or wrapped in the
  GN relay's ``VOICE`` tunnel type.  The relay member for a seat is the
  launcher's existing ``RelayBridge`` (one relay membership per seat), so
  relay voice needs no second hello.  Audio is never stored or recorded.

Architecture (mirrors the main project's proven split of a host agent feeding
a separate overlay program):

```
play.py process (host agent)                overlay helper (this file, Qt)
  SeatAgent/GnClient -- chat/chat-history -- ChatVoiceHub (TCP loopback)
  RelayBridge.voice  <---- JSON lines ---->  ChatVoiceClientCore
  DirectVoiceTransport                        ChatOverlay + VoiceSession
                                              Qt window + Qt audio (lazy)
```

The hub polls ``chat-history`` and forwards new lines; the helper forwards
outgoing lines as ``op=chat``.  Voice captured in the helper is encoded there
(gated by ``VoiceSession``) and sent through the hub to the bridge/direct
socket; inbound voice arrives the same way and is decoded/played in the
helper.  If the helper cannot start (no display, Qt audio absent, libopus
absent) the game launch continues -- chat/voice are auxiliary host features.

Limitations (honest omissions, see README "Text chat and voice"):

* the helper window must have keyboard focus for ``T``/``V``/``F3``/``F4``;
  a global hotkey grab is not implemented (same boundary as the main
  project's separate overlay program).  The window itself is kept above a
  fullscreen game (Wayland layer-shell, X11 override-redirect -- see
  ``agdx/overlay_shell.py``), takes the keyboard only while clicked
  (``keyboard_interactivity = on_demand`` / click-to-focus), and drops a held
  PTT when focus leaves, so it never grabs the game's input.  Open-mic
  capture is released on focus loss / minimise / hide as well, and resumes
  only when the helper regains focus: the microphone is never open in the
  background;
* direct transport dials ``[Voice] DirectHost`` for every peer (default
  ``127.0.0.1``): correct for the documented same-PC multi-seat mode and a
  LAN with a known peer host, but the participant table carries no peer host
  field, so multi-host direct voice needs that configured host (and a
  reachable UDP port).  Relay transport has neither caveat;
* relay voice needs the seat's relay bridge (the netns online spawn); with
  ``WorldNetns = 0`` relay voice frames are dropped and logged, direct
  voice still works;
* microphone/speaker devices are exercised only by an operator with real
  hardware -- CI uses the synthetic tone loopback, never a microphone.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import overlay_shell, paths
from .chat_overlay import DEFAULT_QUICK_PHRASES, ChatAction, ChatOverlay
from .voice import (FRAME_SAMPLES, VoiceMode, VoiceSession, encode_mkxv,
                    parse_mkxv, tone_frame, voice_mode_from_name)

_KEY_RE = re.compile(r"^[A-Z0-9]{1,16}$")
_RESERVED_KEYS = {"ENTER", "RETURN", "ESC", "ESCAPE", "BACKSPACE",
                  "UP", "DOWN", "F5", "F6", "F7", "F8"}
_VOICE_MODES = {"off": "off", "listen": "listen", "ptt": "ptt",
                "push-to-talk": "ptt", "open": "open", "open-mic": "open"}


class ChatVoiceError(RuntimeError):
    """A [Chat]/[Voice] configuration error."""


@dataclass
class ChatVoiceConfig:
    chat_enabled: bool = True
    open_key: str = "T"
    quick_phrases: list[str] = field(
        default_factory=lambda: list(DEFAULT_QUICK_PHRASES))
    poll_seconds: float = 0.5
    voice_mode: str = "ptt"            # off | listen | ptt | open
    voice_transport: str = "relay"     # relay | direct
    voice_port: int = 0                # 0 = ephemeral (direct), unused by relay
    voice_direct_host: str = "127.0.0.1"
    ptt_key: str = "V"
    cycle_key: str = "F3"
    mute_key: str = "F4"

    @property
    def voice_on(self) -> bool:
        return self.voice_mode != "off"


def _cfg_bool(value: str, default: bool) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return default


def _key_token(value: str, label: str, default: str) -> str:
    token = str(value or "").strip().upper() or default
    if not _KEY_RE.match(token):
        raise ChatVoiceError(f"{label} must be a key token like T, V or F3 "
                             f"(got {value!r})")
    return token


def read_config(ini_path: str | None = None) -> ChatVoiceConfig:
    """Read ``[Chat]`` and ``[Voice]`` from mkdxhook.ini (defaults first)."""
    path = ini_path or paths.INI
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        try:
            cp.read(path, encoding="latin-1")
        except (OSError, configparser.Error):
            pass

    def get(section: str, key: str, fallback: str) -> str:
        return str(cp.get(section, key, fallback=fallback)).strip()

    chat_enabled = _cfg_bool(get("Chat", "Enabled", "1"), True)
    open_key = _key_token(get("Chat", "OpenKey", "T"), "[Chat] OpenKey", "T")
    phrases: list[str] = []
    for index, default in enumerate(DEFAULT_QUICK_PHRASES, start=1):
        text = get("Chat", f"QuickPhrase{index}", default) or default
        if len(text) > 512:
            raise ChatVoiceError(
                f"[Chat] QuickPhrase{index} must be at most 512 characters")
        phrases.append(text)
    try:
        poll = cp.getfloat("Chat", "PollSeconds", fallback=0.5)
    except (ValueError, configparser.Error) as exc:
        raise ChatVoiceError(f"[Chat] PollSeconds must be a number: {exc}") from exc
    if poll < 0.1:
        raise ChatVoiceError("[Chat] PollSeconds must be >= 0.1")

    mode_raw = get("Voice", "Mode", "ptt").lower()
    if mode_raw not in _VOICE_MODES:
        raise ChatVoiceError(
            f"[Voice] Mode must be off, listen, ptt or open (got {mode_raw!r})")
    transport = get("Voice", "Transport", "relay").lower()
    if transport not in ("relay", "direct"):
        raise ChatVoiceError(
            f"[Voice] Transport must be relay or direct (got {transport!r})")
    try:
        port = cp.getint("Voice", "Port", fallback=0)
    except (ValueError, configparser.Error) as exc:
        raise ChatVoiceError(f"[Voice] Port must be an integer: {exc}") from exc
    if not 0 <= port <= 65535:
        raise ChatVoiceError("[Voice] Port must be 0..65535")
    ptt_key = _key_token(get("Voice", "PttKey", "V"), "[Voice] PttKey", "V")
    cycle_key = _key_token(get("Voice", "CycleKey", "F3"),
                           "[Voice] CycleKey", "F3")
    mute_key = _key_token(get("Voice", "MuteKey", "F4"),
                          "[Voice] MuteKey", "F4")

    special = {"[Chat] OpenKey": open_key, "[Voice] PttKey": ptt_key,
               "[Voice] CycleKey": cycle_key, "[Voice] MuteKey": mute_key}
    seen: dict[str, str] = {}
    for label, token in special.items():
        if token in _RESERVED_KEYS:
            raise ChatVoiceError(
                f"{label}={token} collides with a built-in chat key "
                "(Enter/Esc/Backspace/Up/Down/F5-F8)")
        if token in seen:
            raise ChatVoiceError(
                f"{label}={token} is also used by {seen[token]}; "
                "chat and voice keys must be distinct")
        seen[token] = label

    return ChatVoiceConfig(
        chat_enabled=chat_enabled,
        open_key=open_key,
        quick_phrases=phrases,
        poll_seconds=poll,
        voice_mode=_VOICE_MODES[mode_raw],
        voice_transport=transport,
        voice_port=port,
        voice_direct_host=get("Voice", "DirectHost", "127.0.0.1") or "127.0.0.1",
        ptt_key=ptt_key,
        cycle_key=cycle_key,
        mute_key=mute_key,
    )


def allocate_udp_socket(host: str = "127.0.0.1", preferred: int = 0):
    """Bind (and hold) a UDP socket; return ``(socket, actual_port)``.

    The launcher holds this socket while the seat queues with the port
    advertised in the participant table, then closes it and lets the hub's
    direct transport bind the same port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((host, int(preferred)))
    except OSError:
        sock.close()
        raise
    return sock, int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# direct MKXV transport
# ---------------------------------------------------------------------------

class DirectVoiceTransport:
    """UDP ``MKXV`` sockets: send to peer voice ports, receive datagrams.

    ``on_datagram(slot, mkxv_bytes, addr)`` is called from the receive
    thread for every well-formed datagram.  Malformed datagrams are counted
    and dropped.  No audio is retained beyond the datagram being delivered.
    """

    def __init__(self, bind_host: str = "0.0.0.0", port: int = 0,
                 on_datagram: Callable[[int, bytes, tuple[str, int]], None]
                 | None = None):
        self.bind_host = bind_host
        self.requested_port = int(port)
        self.port = 0
        self.on_datagram = on_datagram
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._peers: dict[int, tuple[str, int]] = {}
        self.sent = 0
        self.received = 0
        self.dropped = 0
        self.last_error = ""

    def set_peers(self, peers: dict[int, tuple[str, int]]) -> None:
        with self._lock:
            self._peers = {int(slot): (str(host), int(port))
                           for slot, (host, port) in peers.items()
                           if int(port) > 0}

    def peers(self) -> dict[int, tuple[str, int]]:
        with self._lock:
            return dict(self._peers)

    def open(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind_host, self.requested_port))
        sock.settimeout(0.2)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        return self.port

    def start(self) -> int:
        if self._sock is None:
            self.open()
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop,
                                            name="agdx-voice-direct",
                                            daemon=True)
            self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def send(self, mkxv: bytes) -> int:
        """Send one MKXV datagram to every configured peer; return the
        number of recipients attempted."""
        sock = self._sock
        if sock is None or self._stop.is_set():
            return 0
        targets = list(self.peers().values())
        sent = 0
        for host, port in targets:
            try:
                sock.sendto(bytes(mkxv), (host, port))
                sent += 1
            except OSError as exc:
                self.last_error = str(exc)
        self.sent += sent
        return sent

    def _loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError as exc:
                self.last_error = str(exc)
                return
            try:
                _seq, slot, _payload = parse_mkxv(data)
            except ValueError:
                self.dropped += 1
                continue
            self.received += 1
            callback = self.on_datagram
            if callback is not None:
                try:
                    callback(slot, bytes(data), addr)
                except Exception as exc:  # noqa: BLE001 - receiver must not die
                    self.last_error = str(exc)

    def snapshot(self) -> dict[str, Any]:
        return {"port": self.port, "peers": self.peers(),
                "sent": self.sent, "received": self.received,
                "dropped": self.dropped, "last_error": self.last_error}


# ---------------------------------------------------------------------------
# play-side hub (host agent <-> overlay helper, JSON lines over loopback TCP)
# ---------------------------------------------------------------------------

def _send_line(sock: socket.socket, obj: dict[str, Any]) -> None:
    sock.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8"))


class ChatVoiceHub:
    """Play-process side: owns the room-plane transports, serves one helper.

    The transport object is duck-typed (implemented in ``play.py``):

    * ``chat_send(text, client_message_id) -> dict`` (authority ``op=chat``)
    * ``chat_history(after, limit) -> dict`` (``op=chat-history``)
    * ``send_voice(mkxv_bytes) -> bool``

    Inbound network voice is pushed in with :meth:`on_voice`.
    """

    def __init__(self, transport: Any, config: ChatVoiceConfig, *,
                 own_slot: int = -1,
                 log: Callable[[str], None] | None = None):
        self.transport = transport
        self.config = config
        self.own_slot = int(own_slot)
        self._log = log or (lambda m: print(m, file=sys.stderr, flush=True))
        self.token = secrets.token_hex(16)
        self._cursor = 0
        self._sock: Optional[socket.socket] = None
        self._conn: Optional[socket.socket] = None
        self._send_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._client_hello: dict[str, Any] = {}
        self._last_poll_error = ""
        self.stats = {"chat_sent": 0, "chat_errors": 0, "voice_in": 0,
                      "voice_out": 0, "voice_dropped": 0, "messages": 0}
        self.port = 0

    # -- lifecycle -----------------------------------------------------------

    def start(self) -> tuple[str, int]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(4)
        sock.settimeout(0.2)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        for target in (self._accept_loop, self._poll_loop):
            thread = threading.Thread(target=target, name="agdx-chatvoice-hub",
                                      daemon=True)
            self._threads.append(thread)
            thread.start()
        return "127.0.0.1", self.port

    def stop(self) -> None:
        self._stop.set()
        for conn in (self._conn, self._sock):
            if conn is not None:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
        for thread in self._threads:
            thread.join(timeout=2.0)
        self._threads = []

    def client_connected(self) -> bool:
        return bool(self._client_hello)

    def cursor(self) -> int:
        return self._cursor

    # -- network voice in (called by the play-side transport) ------------------

    def on_voice(self, slot: int, mkxv: bytes) -> None:
        self.stats["voice_in"] += 1
        self._send_to_client({"type": "voice", "slot": int(slot),
                              "data": bytes(mkxv).hex()})

    # -- accept / client reader --------------------------------------------------

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                conn, _addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if self._conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            self._conn = conn
            thread = threading.Thread(target=self._client_loop,
                                      name="agdx-chatvoice-client",
                                      daemon=True)
            self._threads.append(thread)
            thread.start()

    def _client_loop(self) -> None:
        conn = self._conn
        if conn is None:
            return
        buffer = b""
        try:
            while not self._stop.is_set():
                data = conn.recv(65536)
                if not data:
                    break
                buffer += data
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.strip() and not self._handle(
                            line.decode("utf-8", "replace")):
                        return
        except OSError:
            pass
        finally:
            if self._conn is conn:
                self._conn = None
                self._client_hello = {}
            try:
                conn.close()
            except OSError:
                pass

    def _handle(self, line: str) -> bool:
        """Handle one client line; return False to drop this connection."""
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            return True
        if not isinstance(obj, dict):
            return True
        kind = obj.get("type")
        if kind == "hello":
            if obj.get("token") != self.token:
                self._log("[chatvoice] rejected helper with a bad token")
                return False
            self._client_hello = obj
            self._send_to_client({
                "type": "welcome", "voice_mode": self.config.voice_mode,
                "voice_transport": self.config.voice_transport,
                "chat_enabled": self.config.chat_enabled,
                "cursor": self._cursor})
            return True
        if not self._client_hello:
            return True
        if kind == "chat":
            text = str(obj.get("text", ""))
            client_id = str(obj.get("client_id") or
                            ("agdx-" + uuid.uuid4().hex[:24]))
            try:
                reply = self.transport.chat_send(text, client_id)
                seq = int((reply.get("message") or {}).get("seq", 0))
                self.stats["chat_sent"] += 1
                self._send_to_client({"type": "chat_ack", "ok": True,
                                      "seq": seq,
                                      "idempotent": bool(reply.get("idempotent"))})
            except Exception as exc:  # noqa: BLE001 - report, keep serving
                self.stats["chat_errors"] += 1
                self._send_to_client({"type": "chat_ack", "ok": False,
                                      "error": str(exc)})
        elif kind == "voice":
            try:
                mkxv = bytes.fromhex(str(obj.get("data", "")))
                parse_mkxv(mkxv)
            except (ValueError, TypeError):
                self.stats["voice_dropped"] += 1
                return True
            self.stats["voice_out"] += 1
            try:
                self.transport.send_voice(mkxv)
            except Exception as exc:  # noqa: BLE001
                self._log(f"[chatvoice] voice send failed: {exc}")
        elif kind == "status":
            self._send_to_client({"type": "status", "stats": dict(self.stats),
                                  "cursor": self._cursor,
                                  "client": self._client_hello.get("name", "")})
        return True

    def _send_to_client(self, obj: dict[str, Any]) -> bool:
        conn = self._conn
        if conn is None or not self._client_hello:
            return False
        with self._send_lock:
            try:
                _send_line(conn, obj)
                return True
            except OSError:
                return False

    # -- chat poll ----------------------------------------------------------------

    def _poll_loop(self) -> None:
        # The cursor starts at 0, so a helper attaching mid-room receives
        # the room's bounded log (at most 200 lines) on its first poll --
        # the same bounded history the authority keeps.  The cursor only
        # advances past lines actually delivered to a connected helper.
        while not self._stop.wait(self.config.poll_seconds):
            if not self.config.chat_enabled or not self.client_connected():
                continue
            try:
                reply = self.transport.chat_history(self._cursor, 50)
            except Exception as exc:  # noqa: BLE001 - log changes only
                message = str(exc)
                if message != self._last_poll_error:
                    self._last_poll_error = message
                    self._log(f"[chatvoice] chat poll failed: {message}")
                continue
            self._last_poll_error = ""
            delivered_to = self._cursor
            for row in reply.get("messages", []):
                seq = int(row.get("seq", 0))
                if not self._send_to_client({
                        "type": "msg", "seq": seq,
                        "slot": int(row.get("slot", -1)),
                        "name": str(row.get("display_name", "?")),
                        "text": str(row.get("text", "")),
                        "peer_id": str(row.get("peer_id", "")),
                        "round": row.get("round")}):
                    break
                self.stats["messages"] += 1
                delivered_to = max(delivered_to, seq)
            self._cursor = delivered_to
            nxt = reply.get("next_after")
            if nxt is not None and int(nxt) <= delivered_to:
                self._cursor = max(self._cursor, int(nxt))


# ---------------------------------------------------------------------------
# helper-side core (GUI-independent; the Qt window is a thin view over this)
# ---------------------------------------------------------------------------

class CaptureController:
    """Owns the one microphone source, opened only while capture is wanted.

    ``open_source()`` returns a *started* capture device (the Qt
    ``QAudioSource`` in the helper window, a fake in tests) and may raise when
    no device exists; ``close_source(source)`` releases it (default:
    ``source.stop()``).  ``sync(wanted)`` is called from the helper timer with
    ``voice.wants_capture()`` -- which is already false while the window is in
    the background, so open-mic capture is released on focus loss and only
    reopened on focus regain.  No audio data passes through this class.
    """

    def __init__(self, open_source: Callable[[], Any],
                 close_source: Callable[[Any], None] | None = None):
        self._open_source = open_source
        self._close_source = close_source
        self.source: Any = None
        self.opened = 0
        self.closed = 0
        self.error = ""

    def sync(self, wanted: bool) -> str:
        """Apply one decision; return ``"opened"``, ``"closed"`` or ``""``."""
        if wanted:
            if self.source is not None:
                return ""
            try:
                self.source = self._open_source()
            except Exception as exc:  # noqa: BLE001 - capture is optional
                self.error = str(exc)
                return ""
            self.error = ""
            self.opened += 1
            return "opened"
        if self.source is None:
            return ""
        source, self.source = self.source, None
        try:
            if self._close_source is not None:
                self._close_source(source)
            elif hasattr(source, "stop"):
                source.stop()
        except Exception:  # noqa: BLE001 - release must never fail the helper
            pass
        self.closed += 1
        return "closed"

    def close(self) -> None:
        self.sync(False)

    def is_open(self) -> bool:
        return self.source is not None


class ChatVoiceClientCore:
    """Overlay + voice models plus the hub connection.  No Qt required."""

    def __init__(self, config: ChatVoiceConfig, *, name: str = "PLAYER",
                 slot: int = -1, peer_id: str = "", codec=None,
                 on_pcm: Callable[[int, list[int]], bool] | None = None,
                 on_change: Callable[[], None] | None = None):
        self.config = config
        self.name = name or "PLAYER"
        self.slot = int(slot)
        self.peer_id = peer_id
        self.overlay = ChatOverlay(
            self.name, open_key=config.open_key,
            quick_phrases=config.quick_phrases)
        self.voice = VoiceSession(
            voice_mode_from_name(config.voice_mode), codec=codec,
            ptt_key=config.ptt_key, cycle_key=config.cycle_key,
            mute_key=config.mute_key)
        self._on_pcm = on_pcm
        self._on_change = on_change
        self._sock: Optional[socket.socket] = None
        self._reader: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self._voice_seq = 0
        self.welcome: dict[str, Any] = {}
        self.last_chat_error = ""

    def set_callbacks(self, on_pcm=None, on_change=None) -> None:
        """Install GUI callbacks (the Qt window calls this; tests inject
        collectors through the constructor instead)."""
        if on_pcm is not None:
            self._on_pcm = on_pcm
        if on_change is not None:
            self._on_change = on_change

    # -- connection --------------------------------------------------------------

    def connect(self, host: str, port: int, token: str,
                timeout: float = 5.0) -> None:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        sock.settimeout(None)
        self._sock = sock
        self._send({"type": "hello", "token": token, "name": self.name,
                    "slot": self.slot, "peer_id": self.peer_id})
        self._reader = threading.Thread(target=self._read_loop,
                                        name="agdx-chatvoice-helper",
                                        daemon=True)
        self._reader.start()

    def disconnect(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._reader is not None:
            self._reader.join(timeout=2.0)
            self._reader = None

    def connected(self) -> bool:
        return self._sock is not None

    def _send(self, obj: dict[str, Any]) -> bool:
        sock = self._sock
        if sock is None:
            return False
        with self._send_lock:
            try:
                _send_line(sock, obj)
                return True
            except OSError:
                return False

    def _read_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        buffer = b""
        try:
            while not self._stop.is_set():
                data = sock.recv(65536)
                if not data:
                    break
                buffer += data
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.strip():
                        self._dispatch(line.decode("utf-8", "replace"))
        except OSError:
            pass

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _dispatch(self, line: str) -> None:
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict):
            return
        kind = obj.get("type")
        if kind == "welcome":
            self.welcome = obj
            self._changed()
        elif kind == "msg":
            peer_id = str(obj.get("peer_id", ""))
            own = (peer_id == self.peer_id) if peer_id else \
                (int(obj.get("slot", -2)) == self.slot)
            self.overlay.receive(int(obj.get("seq", 0)),
                                 int(obj.get("slot", -1)),
                                 str(obj.get("name", "?")),
                                 str(obj.get("text", "")), own)
            self._changed()
        elif kind == "voice":
            self._receive_voice(int(obj.get("slot", -1)),
                                str(obj.get("data", "")))
        elif kind == "chat_ack":
            if not obj.get("ok"):
                self.last_chat_error = str(obj.get("error", "chat failed"))
            self._changed()

    def _receive_voice(self, slot: int, hex_data: str) -> None:
        try:
            mkxv = bytes.fromhex(hex_data)
            seq, _wire_slot, payload = parse_mkxv(mkxv)
        except (ValueError, TypeError):
            self.voice.note_dropped("bad-mkxv")
            self._changed()
            return
        self._deliver_voice(
            slot, self.voice.receive_packet(slot, seq, payload))
        self._changed()

    def _deliver_voice(self, slot: int, frames) -> None:
        """Hand decoded frames to the playback callback (the Qt sink queues
        them; without a sink they are dropped after counting)."""
        for pcm in frames:
            if not pcm or not self.voice.wants_playback() \
                    or self._on_pcm is None:
                continue
            try:
                if self._on_pcm(slot, pcm):
                    self.voice.note_played()
            except Exception as exc:  # noqa: BLE001 - audio must not kill chat
                self.voice.note_dropped(f"playback: {exc}")

    # -- input (called by the window) ----------------------------------------------

    def key_press(self, token: str) -> bool:
        """Voice keys win over the composer (proven main-overlay dispatch):
        ``V``/``F3``/``F4`` never reach the chat composer."""
        raw = str(token or "")
        if self.voice.key_down(raw):
            self._changed()
            return True
        action = self.overlay.key(raw)
        if action in (ChatAction.SEND, ChatAction.QUICK_PHRASE):
            text = self.overlay.take_outgoing()
            if text:
                self._send({"type": "chat", "text": text,
                            "client_id": "agdx-" + uuid.uuid4().hex[:24]})
        if action != ChatAction.NONE:
            self._changed()
        return action != ChatAction.NONE

    def key_release(self, token: str) -> bool:
        changed = self.voice.key_up(str(token or ""))
        if changed:
            self._changed()
        return changed

    def release_ptt(self) -> bool:
        """Safety net for focus loss: never leave the microphone open."""
        changed = self.voice.release_ptt()
        if changed:
            self._changed()
        return changed

    def set_focus(self, focused: bool) -> bool:
        """The helper window gained or lost focus / visibility.

        Losing focus backgrounds the session: open-mic capture stops (the
        helper timer then releases the microphone) and a held PTT is
        dropped.  Regaining focus only re-enables open-mic capture; a PTT
        stays released until pressed again.  Returns True when the state
        changed.
        """
        changed = self.voice.set_background(not focused)
        if changed:
            self._changed()
        return changed

    def capture_pcm(self, samples) -> bool:
        """Encode one captured frame if (and only if) the session is
        transmitting, and forward it to the hub."""
        packet = self.voice.encode_frame(samples)
        if packet is None:
            return False
        wire = encode_mkxv(self._voice_seq, self.slot if 0 <= self.slot <= 255 else 0,
                           packet)
        self._voice_seq = (self._voice_seq + 1) & 0xFFFFFFFF
        if self._send({"type": "voice", "data": wire.hex()}):
            self.voice.note_sent(len(packet))
            return True
        return False

    def tick(self, now: float) -> None:
        self.overlay.tick(now)
        for slot, pcm in self.voice.tick(now):
            self._deliver_voice(slot, [pcm])

    def status_text(self) -> str:
        return f"{self.overlay.status_line()} | voice {self.voice.summary()}"


# ---------------------------------------------------------------------------
# loopback self-test (no game, no microphone, no Qt, no files)
# ---------------------------------------------------------------------------

def run_voice_loopback(frames: int = 50) -> dict[str, Any]:
    """Synthetic-tone voice loopback over a real UDP socket on loopback.

    Mirrors the proven main-project checks: PTT-up must not encode, PTT-held
    frames round-trip through MKXV+Opus, and the F3/F4 mode cycle gates
    transmission exactly.  A malformed packet is dropped, not decoded."""
    voice = VoiceSession(VoiceMode.PUSH_TO_TALK)
    result: dict[str, Any] = {"ok": False, "codec": "none",
                              "opus_available": voice.available(),
                              "codec_error": voice.codec_error()}
    if not voice.available():
        result["error"] = "opus unavailable"
        return result
    result["codec"] = "opus"

    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", 0))
    receiver.settimeout(0.5)
    port = receiver.getsockname()[1]
    sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        result["idle_transmits"] = voice.should_transmit()
        result["idle_wants_capture"] = voice.wants_capture()
        phase = 0.0
        pcm, phase = tone_frame(phase)
        result["idle_encoded"] = voice.encode_frame(pcm) is not None

        voice.key_down("V")
        result["ptt_transmits"] = voice.should_transmit()
        sent = received = decoded = 0
        seq = 0
        for _ in range(frames):
            pcm, phase = tone_frame(phase)
            packet = voice.encode_frame(pcm)
            if packet is None:
                continue
            wire = encode_mkxv(seq, 0, packet)
            seq += 1
            sender.sendto(wire, ("127.0.0.1", port))
            voice.note_sent(len(packet))
            sent += 1
            try:
                data, _addr = receiver.recvfrom(65535)
            except OSError:
                continue
            if len(data) <= 10 or not data.startswith(b"MKXV"):
                continue
            got_seq, _slot, payload = parse_mkxv(data)
            if got_seq != seq - 1:
                continue
            pcm_out = voice.decode_packet(payload)
            if pcm_out is not None:
                voice.note_played()
                decoded += 1
            received += 1

        voice.key_up("V")
        result["released_transmits"] = voice.should_transmit()
        voice.key_down("F3")   # ptt -> open
        result["open_transmits"] = voice.should_transmit()
        voice.key_down("F3")   # open -> listen
        result["listen_transmits"] = voice.should_transmit()
        voice.key_down("F3")   # listen -> off
        result["off_transmits"] = voice.should_transmit()
        result["off_wants_capture"] = voice.wants_capture()
        voice.key_down("F3")   # off -> ptt
        voice.key_down("F4")    # mute on (ptt mode, not held)
        result["muted_transmits"] = voice.should_transmit()
        voice.key_down("F4")
        voice.decode_packet(None)          # malformed: dropped, not decoded
        voice.decode_packet(b"x" * 2000)
        stats = voice.stats()
        result.update({
            "sent": sent, "received": received, "decoded": decoded,
            "peak_rms": round(stats.peak_rms, 7),
            "stats": {"captured": stats.frames_captured,
                      "encoded": stats.frames_encoded,
                      "sent": stats.frames_sent,
                      "received": stats.frames_received,
                      "decoded": stats.frames_decoded,
                      "played": stats.frames_played,
                      "dropped": stats.frames_dropped,
                      "bytes_sent": stats.bytes_sent,
                      "bytes_received": stats.bytes_received},
            "summary": voice.summary()})
        result["ok"] = bool(
            not result["idle_transmits"] and not result["idle_wants_capture"]
            and not result["idle_encoded"] and result["ptt_transmits"]
            and sent >= 45 and received >= 45 and decoded >= 45
            and stats.peak_rms > 0.005
            and not result["released_transmits"] and result["open_transmits"]
            and not result["listen_transmits"] and not result["off_transmits"]
            and not result["off_wants_capture"]
            and not result["muted_transmits"]
            and stats.frames_dropped >= 2)
    finally:
        receiver.close()
        sender.close()
        voice.close()
    return result


def check_info(config: ChatVoiceConfig, codec=None) -> dict[str, Any]:
    """Headless ``--check`` payload (also used with a fake codec in tests)."""
    probe = VoiceSession(voice_mode_from_name(config.voice_mode), codec=codec)
    try:
        return {"ok": True, "chat_enabled": config.chat_enabled,
                "open_key": config.open_key,
                "quick_phrases": list(config.quick_phrases),
                "voice_mode": config.voice_mode,
                "voice_transport": config.voice_transport,
                "voice_port": config.voice_port,
                "voice_direct_host": config.voice_direct_host,
                "ptt_key": config.ptt_key, "cycle_key": config.cycle_key,
                "mute_key": config.mute_key,
                "opus_available": probe.available(),
                "codec_error": probe.codec_error(),
                "voice": probe.summary()}
    finally:
        probe.close()


# ---------------------------------------------------------------------------
# Qt overlay window (lazy Qt import; capture/playback via QtMultimedia)
# ---------------------------------------------------------------------------

def _qt_key_token(event) -> str:
    """Map a Qt key event to the model token (``T``, ``ENTER``, ``F5``...)."""
    from PySide6.QtCore import Qt
    key = event.key()
    text = event.text()
    if key == Qt.Key_Return or key == Qt.Key_Enter:
        return "ENTER"
    if key == Qt.Key_Escape:
        return "ESC"
    if key == Qt.Key_Backspace:
        return "BACKSPACE"
    if key == Qt.Key_Up:
        return "UP"
    if key == Qt.Key_Down:
        return "DOWN"
    if Qt.Key_F1 <= key <= Qt.Key_F24:
        return "F%d" % (key - Qt.Key_F1 + 1)
    if len(text) == 1 and text.isprintable():
        return text
    if Qt.Key_A <= key <= Qt.Key_Z:
        return chr(key)
    if Qt.Key_0 <= key <= Qt.Key_9:
        return chr(key)
    return ""


def run_overlay_window(core: ChatVoiceClientCore, *,
                       exit_after_ms: int = 0) -> int:
    """Show the always-on-top helper window and run the Qt event loop.

    ``exit_after_ms`` is a smoke-test hook: when positive the loop quits after
    that many milliseconds instead of waiting for the window to close.

    Voice devices are QtMultimedia ``QAudioSource``/``QAudioSink`` when
    present; without a device (or without QtMultimedia) playback is
    counter-only and capture simply never starts -- chat keeps working.
    Capture is started only while ``voice.wants_capture()`` is true, so the
    microphone is never opened in off/listen/muted/PTT-up states nor while the
    window is in the background, and no audio is ever written to disk by this
    helper."""
    try:
        from PySide6.QtCore import QEvent, Qt, QTimer
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import (QApplication, QLabel, QVBoxLayout,
                                       QWidget)
        from . import theme as arcade_theme
    except Exception as exc:  # noqa: BLE001 - Qt is optional for the helper
        print(f"[chatvoice] Qt unavailable, overlay window disabled: {exc}",
              file=sys.stderr, flush=True)
        return 2

    audio = {"sink": None, "capture_io": None,
             "playback_io": None, "buffer": [], "error": ""}
    try:
        from PySide6.QtMultimedia import (QAudioFormat, QAudioSink,
                                          QAudioSource, QMediaDevices)
    except Exception as exc:  # noqa: BLE001
        audio["error"] = f"QtMultimedia unavailable: {exc}"
        QAudioSource = QAudioSink = None  # type: ignore[assignment]

    # Decoded PCM arrives on the IPC reader thread; Qt widgets and the
    # audio sink are only touched from the GUI thread (the 50 ms timer
    # below drains this queue).  Counting a queued frame as played is the
    # same honesty level as the proven overlay counting a pushed frame.
    import queue as _queue
    pcm_queue: _queue.Queue = _queue.Queue()

    def play_pcm(_slot: int, pcm: list[int]) -> bool:
        if audio.get("playback_io") is None:
            return False
        pcm_queue.put(list(pcm))
        return True

    def drain_pcm() -> None:
        device = audio.get("playback_io")
        if device is None:
            return
        import array
        while True:
            try:
                pcm = pcm_queue.get_nowait()
            except _queue.Empty:
                return
            try:
                device.write(array.array("h", pcm).tobytes())
            except Exception as exc:  # noqa: BLE001
                audio["error"] = f"playback: {exc}"
                return

    core.set_callbacks(on_pcm=play_pcm)

    # Decide the overlay path before QApplication: Qt reads the platform and
    # Wayland shell integration from the environment at construction.
    plan = overlay_shell.prepare_environment()
    app = QApplication([])

    class OverlayWindow(QWidget):
        def keyPressEvent(self, event):  # noqa: N802 - Qt override name
            token = _qt_key_token(event)
            if token and not event.isAutoRepeat():
                core.key_press(token)
                refresh()
            event.accept()

        def focusInEvent(self, event):  # noqa: N802 - Qt override name
            # Open-mic capture follows the helper's focus; a PTT stays
            # released until the key is pressed again.
            core.set_focus(True)
            refresh()
            event.accept()

        def focusOutEvent(self, event):  # noqa: N802 - Qt override name
            # A held PTT whose release goes to another window would keep the
            # mic open; drop it as soon as focus leaves the helper.  Open-mic
            # capture stops too: the mic is never open in the background.
            core.set_focus(False)
            refresh()
            event.accept()

        def showEvent(self, event):  # noqa: N802 - Qt override name
            # Shown or restored: capture may resume.  A show while minimised
            # stays in the background until WindowStateChange restores it.
            core.set_focus(not self.isMinimized())
            refresh()
            super().showEvent(event)

        def hideEvent(self, event):  # noqa: N802 - Qt override name
            # Hidden helper: no capture.  No refresh() here -- it re-shows.
            core.set_focus(False)
            super().hideEvent(event)

        def changeEvent(self, event):  # noqa: N802 - Qt override name
            # A Wayland layer surface receives keys without the widget ever
            # getting Qt keyboard focus, so focusOutEvent alone is not
            # enough there: window deactivation is the event that actually
            # arrives (measured 2026-12-16).  Both paths background the
            # session, and set_focus() is idempotent.
            if event.type() == QEvent.Type.ActivationChange:
                core.set_focus(self.isActiveWindow())
                refresh()
            elif event.type() == QEvent.Type.WindowStateChange:
                core.set_focus(not self.isMinimized())
                refresh()
            super().changeEvent(event)

        def mousePressEvent(self, event):  # noqa: N802 - Qt override name
            # An override-redirect X11 window is never focused by the WM, so
            # clicking it must set X input focus itself (no grab: the game
            # keeps its input until this click).  Wayland on-demand keyboard
            # interactivity is handled by the compositor.
            overlay_shell.focus_on_click(self)
            super().mousePressEvent(event)

        def keyReleaseEvent(self, event):  # noqa: N802 - Qt override name
            # X11 auto-repeat sends release+press pairs while a key is held;
            # treating the synthetic release as a real one drops a held PTT
            # ~660 ms in (live 2-seat proof).  Only a real release ends it.
            if event.isAutoRepeat():
                event.accept()
                return
            token = _qt_key_token(event)
            if token:
                core.key_release(token)
                refresh()
            event.accept()

    window = OverlayWindow()
    window.setObjectName("chatOverlay")
    window.setWindowTitle("Arcade GDX chat")
    window.setStyleSheet(arcade_theme.chat_overlay_qss())
    window.setFont(QFont(arcade_theme.mono_family(), 11))
    layout = QVBoxLayout(window)
    header = QLabel(""); header.setObjectName("chatHeader")
    body = QLabel("")
    status = QLabel(""); status.setObjectName("chatStatus")
    for widget in (header, body, status):
        widget.setStyleSheet("background:transparent;border:none;")
        layout.addWidget(widget)
    # Flags first: setWindowFlags() may re-create the native window and reset
    # geometry, so resize/move must come after it.
    shell_report = overlay_shell.configure_window(window, plan)
    window.resize(640, 150)
    window.move(plan.margin, plan.margin)
    print(f"[chatvoice] {overlay_shell.describe_report(shell_report)}",
          file=sys.stderr, flush=True)

    def audio_format():
        fmt = QAudioFormat()
        fmt.setSampleRate(48000)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.Int16)
        return fmt

    def open_capture():
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            raise RuntimeError("no audio input device")
        source = QAudioSource(device, audio_format())
        # Qt6: start() returns the QIODevice to read PCM from.
        audio["capture_io"] = source.start()
        audio["buffer"] = []
        return source

    capture = CaptureController(open_capture)

    def sync_audio() -> None:
        if QAudioSource is None:
            return
        # Capture: open only while the session wants to transmit -- false in
        # the background, so open-mic releases the mic on focus loss and
        # reopens it only on focus regain.
        if capture.sync(core.voice.wants_capture()) == "closed":
            audio["capture_io"] = None
            audio["buffer"] = []
        if capture.error:
            audio["error"] = f"capture: {capture.error}"
        # Playback: open only in modes that play (not off).
        if core.voice.wants_playback() and audio["sink"] is None:
            try:
                device = QMediaDevices.defaultAudioOutput()
                if device.isNull():
                    raise RuntimeError("no audio output device")
                sink = QAudioSink(device, audio_format())
                audio["playback_io"] = sink.start()
                audio["sink"] = sink
            except Exception as exc:  # noqa: BLE001
                audio["error"] = f"playback: {exc}"
        elif not core.voice.wants_playback() and audio["sink"] is not None:
            try:
                audio["sink"].stop()
            except Exception:
                pass
            audio["sink"] = None
            audio["playback_io"] = None
        # Drain whatever the capture device produced into 20 ms frames.
        capture_io = audio.get("capture_io")
        if capture_io is not None:
            try:
                # Drain *every* complete frame the device has queued.  Reading
                # only one frame per 50 ms timer tick sent ~38 % of a PTT hold
                # and discarded the rest (live latency harness, 2026-12-16).
                import array
                frame_bytes = FRAME_SAMPLES * 2
                while capture_io.bytesAvailable() >= frame_bytes:
                    data = bytes(capture_io.read(frame_bytes))
                    if len(data) < frame_bytes:
                        break
                    samples = array.array("h")
                    samples.frombytes(data)
                    audio["buffer"].extend(samples.tolist())
                    while len(audio["buffer"]) >= FRAME_SAMPLES:
                        frame = audio["buffer"][:FRAME_SAMPLES]
                        del audio["buffer"][:FRAME_SAMPLES]
                        core.capture_pcm(frame)
            except Exception as exc:  # noqa: BLE001
                audio["error"] = f"capture read: {exc}"

    def refresh() -> None:
        core.tick(time.monotonic())
        header.setText(f"{core.name}  |  voice {core.voice.summary()}")
        rows = core.overlay.rows(6)
        body.setText("\n".join(rows) if rows else
                     "(no chat yet -- press T to write, F5-F8 quick phrases)")
        extra = ""
        if core.last_chat_error:
            extra = f"  last send failed: {core.last_chat_error}"
        if audio.get("error"):
            extra += f"  audio unavailable: {audio['error']}"
        status.setText(core.overlay.status_line() + extra)
        window.show()

    # The IPC reader thread only sets this flag; all widget updates happen
    # on the GUI thread (immediately from key handlers, otherwise here).
    refresh_pending = threading.Event()

    def request_refresh() -> None:
        refresh_pending.set()

    core.set_callbacks(on_change=request_refresh)
    timer = QTimer(window)

    def on_timer() -> None:
        refresh_pending.clear()
        core.tick(time.monotonic())
        sync_audio()
        drain_pcm()
        refresh()
        # Override-redirect X11 focus is ours to hand back: while idle, with
        # the pointer outside, return the keyboard to the window under it
        # (the game).  Never while composing or holding PTT.
        if not core.overlay.composing() and not core.voice.ptt_held():
            overlay_shell.release_focus_if_idle(window)

    timer.timeout.connect(on_timer)
    timer.start(50)
    # Closing the helper must not leave a held PTT (and the mic) open.
    app.aboutToQuit.connect(core.release_ptt)
    refresh()
    window.show()
    if exit_after_ms > 0:
        QTimer.singleShot(int(exit_after_ms), app.quit)
    return int(app.exec())


# ---------------------------------------------------------------------------
# CLI: agdx chatvoice [--loopback | --check | (helper window defaults)]
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agdx chatvoice",
        description="Host chat/voice overlay helper for the online room plane.")
    ap.add_argument("--config", default="",
                    help="mkdxhook.ini path (default: the launcher INI)")
    ap.add_argument("--loopback", action="store_true",
                    help="synthetic voice loopback over UDP (no mic, no game)")
    ap.add_argument("--check", action="store_true",
                    help="print chat/voice config + codec status as JSON")
    ap.add_argument("--ipc-host", default="127.0.0.1")
    ap.add_argument("--ipc-port", type=int, default=0)
    ap.add_argument("--name", default="PLAYER")
    ap.add_argument("--slot", type=int, default=-1)
    ap.add_argument("--peer-id", default="")
    ap.add_argument("--voice-mode", default="")
    args = ap.parse_args(argv)

    try:
        config = read_config(args.config or None)
    except ChatVoiceError as exc:
        print(f"chatvoice: {exc}", file=sys.stderr)
        return 2
    if args.voice_mode:
        canonical = _VOICE_MODES.get(args.voice_mode.strip().lower())
        if canonical is None:
            print(f"chatvoice: --voice-mode must be off, listen, ptt or open",
                  file=sys.stderr)
            return 2
        config.voice_mode = canonical

    if args.loopback:
        result = run_voice_loopback()
        print(json.dumps(result, separators=(",", ":")))
        return 0 if result.get("ok") else 1
    if args.check:
        print(json.dumps(check_info(config), separators=(",", ":")))
        return 0

    token = os.environ.get("ARCADEGDX_CHATVOICE_TOKEN", "")
    if not args.ipc_port or not token:
        print("chatvoice: this helper is normally started by --play with an "
              "IPC endpoint; use --loopback or --check for a standalone test",
              file=sys.stderr)
        return 2
    core = ChatVoiceClientCore(config, name=args.name, slot=args.slot,
                               peer_id=args.peer_id)
    try:
        core.connect(args.ipc_host, args.ipc_port, token)
    except OSError as exc:
        print(f"chatvoice: cannot connect to the launcher hub: {exc}",
              file=sys.stderr)
        return 2
    try:
        return run_overlay_window(core)
    finally:
        core.disconnect()


if __name__ == "__main__":
    raise SystemExit(main())
