# Vendored from mariokartdx-systemes3-recomp services/mkdx_auth/gn.py (2026-12-15).
# Independent GN world plane: room authority + UDP relay; no Namco/All.Net/TeknoParrot interop.

"""Independent GN world plane: rendezvous, room authority and UDP relay.

The guest's matchmaking is **peer messaging**, not an HTTP endpoint.  The
evidenced transport (``docs/plans/re/gn-protocol.md``) is:

* a discovery heartbeat, exactly eight bytes
  ``4D 4B 33 12 | 10 | phase | group | slot``, sent to
  ``255.255.255.255:20199``;
* session frames ``TYPE | LEN_BE16 | PAYLOAD`` on unicast UDP, normally
  ``20100``, to the source address the peer was discovered at.

There is **no server address anywhere in the send path** (``online-protocol.md``
§5, ``gn-protocol.md`` §4).  A world service therefore cannot be an HTTP
counterpart and cannot be contacted by the guest directly.  What it can be is:

1. a **rendezvous + room authority**: a host-side *world agent* joins a room and
   receives a slot, a group id, a virtual address and the participant table;
2. an **optional UDP relay**: the agent bridges the cabinet's local L2 segment
   to the relay, which replicates the original Ethernet frames between the
   room's members.  The guest's discovery bytes and session frames are then
   unchanged, and because the segment is bridged (not NATed) the peer source
   addresses the guest learns from discovery still work.

This module implements both.  It is **not** Namco All.Net, **not** AMAuthd and
**not** TeknoParrot's service; it is an independent counterpart.  The original
All.Net service is gone and there is no interoperability claim.

Layers
------

``TunnelCodec``
    The agent-to-relay envelope.  It wraps one complete Ethernet frame; the
    wrapped bytes are never rewritten.

``GnRelay``
    A userspace L2 hub over UDP.  One UDP socket, rooms keyed by id, members
    keyed by the source address the relay sees (so NAT works for the member
    side).  Broadcast and unicast frames are both replicated to every other
    member of the room: each member's local bridge does the final delivery.

``RoomAuthority``
    Queue, preference grouping, room/slot/group allocation, the participant
    table, round lifecycle (forming -> started -> finished -> requeue) and
    disconnect handling.  Discovery of the game's own matching scene is the
    agent's job; the authority records what the agent observes.

``GnService``
    Owns one control socket (JSON, agent-only) and one relay socket (binary).

Both sockets are UDP.  The control plane is request/response with a request id
so an agent can retry; every operation that mutates a room is idempotent.

Room-plane extras (all ours, none claimed as a Namco/TP protocol):

* **nearby priority** — queue preferences are grouped by mode/class/course/
  capacity; inside one group the oldest ticket picks its nearest region first
  (``REGION_NEIGHBOURS``) and only then fills with distant peers.  A strict
  queue can put the region back in the grouping key.
* **disconnect continues** — a member that drops mid-race is excluded from the
  expected set; the survivors finish, and their reported positions are
  normalised into a permutation.  A 4-cabinet race therefore continues with 3.
* **exactly-once result commit** — every finished/abandoned round gets one
  commit record with a stable ``commit_id``.  Late results (from a member that
  rejoins after the commit) are reported, never merged, and never move a
  position.
* **rejoin** — a dropped member rejoins the same room and slot, and receives
  the round's committed result (``dnf`` when it did not finish).
* **room chat and voice datagrams** — race-scoped text chat (bounded, idempotent
  by client id) with the participant's card-profile display name, and a
  ``VOICE`` tunnel type that the relay replicates like guest frames but
  accounts separately.  Voice payloads are opaque; the relay never parses or
  stores them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

LOGGER = logging.getLogger("mkdx_auth.gn")

# --- guest-visible constants (evidence, not policy) ------------------------

GN_DISCOVERY_PORT = 20199
GN_SESSION_PORT = 20100
DISCOVERY_MAGIC = b"MK3\x12"
DISCOVERY_CONSTANT = 0x10
DISCOVERY_SIZE = 8
SLOT_COUNT = 4
MIN_FRAME_TOTAL = 3
MAX_FRAME_TOTAL = 0x1FFF

# Cabinet LAN slots on the wire are 0..3 and the room's first member is slot 0
# (both retained runs; `gn-protocol.md` §2.5).  A room always owns the low
# slots so two rooms on one segment cannot collide.
ROOM_SUBNET_PREFIX = "192.168.112."
ROOM_HOST_OCTET = 10  # .11 .. .14 are members, matching tools/lan
FIRST_MEMBER_OCTET = 11

# Nearby priority is our own matchmaking policy, not a guest wire field.  The
# table is symmetric and read as "who is near whom first"; a region the table
# does not know (or an empty region) sorts after the sender's own region but
# before far known regions, so a deployment without regions still matches.
REGION_NEIGHBOURS: dict[str, tuple[str, ...]] = {
    "EU": ("EU", "ME", "AF", "NA", "AP", "SA"),
    "ME": ("ME", "EU", "AF", "AP", "NA", "SA"),
    "AF": ("AF", "EU", "ME", "SA", "NA", "AP"),
    "NA": ("NA", "SA", "EU", "AP", "ME", "AF"),
    "SA": ("SA", "NA", "EU", "AF", "AP", "ME"),
    "AP": ("AP", "ME", "NA", "EU", "SA", "AF"),
}
UNKNOWN_REGION_RANK = 1

# --- independent service constants (our own policy) -----------------------

SERVICE_VERSION = 1
CONTROL_VERSION = 1
TUNNEL_MAGIC = b"MKXR"
TUNNEL_VERSION = 1
TUNNEL_HEADER = struct.Struct("!4sBB")
TUNNEL_DATA = struct.Struct("!4sBBII")  # magic, version, type, room, seq
TUNNEL_HELLO = struct.Struct("!4sBBI B")  # magic, version, type, room, klen
TUNNEL_ACK = struct.Struct("!4sBBI BB I")  # magic, ver, type, room, status, slot, tag
TUNNEL_PING = struct.Struct("!4sBBI 8s Q")  # magic, ver, type, room, nonce, ts
TUNNEL_PONG = struct.Struct("!4sBBI 8s Q")  # magic, ver, type, room, nonce, ts
# VOICE carries the sender slot so the receiver can name the talker.  The slot
# on the client-to-relay leg is ignored and rewritten from the route.
TUNNEL_VOICE = struct.Struct("!4sBBIIB")  # magic, ver, type, room, seq, slot

TUNNEL_TYPE_HELLO = 1
TUNNEL_TYPE_ACK = 2
TUNNEL_TYPE_DATA = 3
TUNNEL_TYPE_BYE = 4
TUNNEL_TYPE_PING = 5
TUNNEL_TYPE_PONG = 6
TUNNEL_TYPE_VOICE = 7

TUNNEL_OK = 0
TUNNEL_ERR_ROOM = 1
TUNNEL_ERR_KEY = 2
TUNNEL_ERR_FULL = 3
TUNNEL_ERR_DUPLICATE = 4

MAX_CONTROL_DATAGRAM = 16384
MAX_TUNNEL_DATAGRAM = 8192
ROOM_ID_BYTES = 4
DEFAULT_QUEUE_TTL = 60.0
DEFAULT_MEMBER_TTL = 45.0
DEFAULT_RESULT_TTL = 900.0
# A closed room is kept this long so a late status/result query can still
# name it; after that it is purged from the authority table (and its relay
# room is already gone).  A reused peer identity must never resolve it.
DEFAULT_ROOM_TTL = 900.0
DEFAULT_PEER_TTL = 300.0
MAX_ROOMS = 256
MAX_FRAMES_PER_ROOM_HELD = 0

# Race-scoped text chat (ours).  512 characters matches the HTTP chat limit's
# spirit; the room keeps a bounded window and never writes it to disk.
MAX_CHAT_CHARS = 512
MAX_CHAT_MESSAGES = 200
DEFAULT_CHAT_PAGE = 50

# A member that vanishes without a BYE (a killed agent, a pulled cable) keeps
# its slot until its frames go quiet.  A race member sends hundreds of frames
# per second, so a few silent seconds means the slot is safe to reclaim for a
# rejoin; forming rooms are unaffected because only a HELLO triggers it.
TUNNEL_STALE_SECONDS = 5.0


class GnError(Exception):
    """A control request that the authority refuses."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# codec
# ---------------------------------------------------------------------------


def encode_discovery(phase: int, group: int, slot: int) -> bytes:
    """The guest's eight-byte heartbeat, byte for byte."""
    if not 0 <= phase <= 0xFF or not 0 <= group <= 0xFF or not 0 <= slot < 4:
        raise ValueError("discovery field out of range")
    return DISCOVERY_MAGIC + bytes((DISCOVERY_CONSTANT, phase, group, slot))


def decode_discovery(data: bytes) -> tuple[int, int, int]:
    if len(data) != DISCOVERY_SIZE:
        raise ValueError("discovery length")
    if data[:4] != DISCOVERY_MAGIC or data[4] != DISCOVERY_CONSTANT:
        raise ValueError("discovery magic")
    return data[5], data[6], data[7]


def is_discovery(data: bytes) -> bool:
    return len(data) == DISCOVERY_SIZE and data[:5] == DISCOVERY_MAGIC + b"\x10"


def region_distance(origin: str, candidate: str) -> int:
    """Rank ``candidate`` relative to ``origin`` (0 = same, larger = farther).

    Empty and unknown regions are "near but unclassified": they sort after a
    same-region peer and before a known but distant region, so a deployment
    that does not configure regions keeps matching (all zeros).
    """
    a = (origin or "").strip().upper()
    b = (candidate or "").strip().upper()
    if a == b:
        return 0
    if not a or not b:
        return UNKNOWN_REGION_RANK
    neighbours = REGION_NEIGHBOURS.get(a)
    if neighbours is None or b not in neighbours:
        return UNKNOWN_REGION_RANK + 1
    return neighbours.index(b) + UNKNOWN_REGION_RANK


def parse_session_frames(data: bytes) -> list[tuple[int, bytes]]:
    """Parse the guest's ``TYPE|BE16`` stream; raise ``ValueError`` if invalid.

    The frame bytes are returned unchanged.  This is used by tests and by the
    agent's diagnostics; the relay never parses them.
    """
    frames: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < MIN_FRAME_TOTAL:
            raise ValueError("short header")
        ftype = data[offset]
        total = (data[offset + 1] << 8) | data[offset + 2]
        if total < MIN_FRAME_TOTAL or total > MAX_FRAME_TOTAL:
            raise ValueError("bad length")
        if offset + total > len(data):
            raise ValueError("truncated")
        frames.append((ftype, data[offset + 3:offset + total]))
        offset += total
    return frames


class TunnelCodec:
    """The agent/relay envelope.  Payload bytes are opaque and unchanged."""

    @staticmethod
    def hello(room_id: int, key: bytes) -> bytes:
        if len(key) > 255:
            raise ValueError("room key too long")
        return TUNNEL_HELLO.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                 TUNNEL_TYPE_HELLO, room_id, len(key)) + key

    @staticmethod
    def data(room_id: int, seq: int, frame: bytes) -> bytes:
        return TUNNEL_DATA.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                TUNNEL_TYPE_DATA, room_id, seq) + frame

    @staticmethod
    def bye(room_id: int) -> bytes:
        return TUNNEL_HEADER.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                  TUNNEL_TYPE_BYE) + struct.pack("!I", room_id)

    @staticmethod
    def ping(room_id: int, nonce: bytes, stamp_ns: int) -> bytes:
        if len(nonce) != 8:
            raise ValueError("nonce must be eight bytes")
        return TUNNEL_PING.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                TUNNEL_TYPE_PING, room_id, nonce, stamp_ns)

    @staticmethod
    def voice(room_id: int, seq: int, slot: int, payload: bytes) -> bytes:
        if not 0 <= slot <= 0xFF:
            raise ValueError("voice slot out of range")
        return TUNNEL_VOICE.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                 TUNNEL_TYPE_VOICE, room_id, seq & 0xFFFFFFFF,
                                 slot) + payload

    @staticmethod
    def decode(data: bytes) -> tuple[int, int, int, bytes]:
        """Return ``(type, room_id, seq_or_status, payload)``.

        ``seq_or_status`` is the DATA/VOICE sequence, the HELLO ACK status, or
        zero.  A VOICE payload starts with its one-byte sender slot.
        """
        if len(data) < TUNNEL_HEADER.size:
            raise ValueError("short tunnel header")
        magic, version, ttype = TUNNEL_HEADER.unpack_from(data, 0)
        if magic != TUNNEL_MAGIC or version != TUNNEL_VERSION:
            raise ValueError("tunnel magic/version")
        if ttype == TUNNEL_TYPE_HELLO:
            if len(data) < TUNNEL_HELLO.size:
                raise ValueError("short hello")
            _m, _v, _t, room, klen = TUNNEL_HELLO.unpack_from(data, 0)
            key = data[TUNNEL_HELLO.size:TUNNEL_HELLO.size + klen]
            if len(key) != klen:
                raise ValueError("short hello key")
            return ttype, room, klen, key
        if ttype == TUNNEL_TYPE_DATA:
            if len(data) < TUNNEL_DATA.size:
                raise ValueError("short data")
            _m, _v, _t, room, seq = TUNNEL_DATA.unpack_from(data, 0)
            return ttype, room, seq, data[TUNNEL_DATA.size:]
        if ttype == TUNNEL_TYPE_VOICE:
            if len(data) < TUNNEL_VOICE.size:
                raise ValueError("short voice")
            _m, _v, _t, room, seq, slot = TUNNEL_VOICE.unpack_from(data, 0)
            return ttype, room, seq, bytes((slot,)) + data[TUNNEL_VOICE.size:]
        if ttype == TUNNEL_TYPE_ACK:
            if len(data) < TUNNEL_ACK.size:
                raise ValueError("short ack")
            _m, _v, _t, room, status, slot, tag = TUNNEL_ACK.unpack_from(data, 0)
            return ttype, room, status, struct.pack("!BI", slot, tag)
        if ttype == TUNNEL_TYPE_PING:
            if len(data) < TUNNEL_PING.size:
                raise ValueError("short ping")
            _m, _v, _t, room, nonce, stamp = TUNNEL_PING.unpack_from(data, 0)
            return ttype, room, 0, nonce + struct.pack("!Q", stamp)
        if ttype == TUNNEL_TYPE_PONG:
            if len(data) < TUNNEL_PONG.size:
                raise ValueError("short pong")
            _m, _v, _t, room, nonce, stamp = TUNNEL_PONG.unpack_from(data, 0)
            return ttype, room, 0, nonce + struct.pack("!Q", stamp)
        if ttype == TUNNEL_TYPE_BYE:
            if len(data) < TUNNEL_HEADER.size + 4:
                raise ValueError("short bye")
            room = struct.unpack_from("!I", data, TUNNEL_HEADER.size)[0]
            return ttype, room, 0, b""
        raise ValueError("unknown tunnel type")

    @staticmethod
    def ack(room_id: int, status: int, slot: int, tag: int) -> bytes:
        return TUNNEL_ACK.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                               TUNNEL_TYPE_ACK, room_id, status, slot, tag)

    @staticmethod
    def pong(room_id: int, nonce: bytes, stamp_ns: int) -> bytes:
        return TUNNEL_PONG.pack(TUNNEL_MAGIC, TUNNEL_VERSION,
                                TUNNEL_TYPE_PONG, room_id, nonce, stamp_ns)


# ---------------------------------------------------------------------------
# relay
# ---------------------------------------------------------------------------


@dataclass
class RelayMember:
    addr: tuple[str, int]
    slot: int
    tag: int
    joined_at: float
    last_seen: float
    frames_in: int = 0
    frames_out: int = 0
    voices_in: int = 0
    voices_out: int = 0


@dataclass
class RelayRoom:
    room_id: int
    key: bytes
    capacity: int
    members: dict[int, RelayMember] = field(default_factory=dict)
    frames_in: int = 0
    frames_out: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    voices_in: int = 0
    voices_out: int = 0
    voice_bytes_in: int = 0
    voice_bytes_out: int = 0
    dropped: int = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "capacity": self.capacity,
            "members": [
                {
                    "slot": member.slot,
                    "addr": list(member.addr),
                    "tag": member.tag,
                    "joined_at": round(member.joined_at, 6),
                    "last_seen": round(member.last_seen, 6),
                    "frames_in": member.frames_in,
                    "frames_out": member.frames_out,
                    "voices_in": member.voices_in,
                    "voices_out": member.voices_out,
                }
                for member in sorted(self.members.values(), key=lambda m: m.slot)
            ],
            "frames_in": self.frames_in,
            "frames_out": self.frames_out,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "voices_in": self.voices_in,
            "voices_out": self.voices_out,
            "voice_bytes_in": self.voice_bytes_in,
            "voice_bytes_out": self.voice_bytes_out,
            "dropped": self.dropped,
        }


class GnRelay:
    """Userspace L2 hub: replicate framed bytes between one room's members.

    One socket serves every room.  A member is identified by the source
    address the relay observes, so a member behind NAT needs only an outbound
    flow.  The relay never parses the guest protocol; it forwards payload
    bytes verbatim.
    """

    def __init__(self, bind: str = "0.0.0.0", port: int = 0,
                 clock: Callable[[], float] = time.monotonic):
        self.bind = bind
        self.requested_port = port
        self.clock = clock
        self.port = 0
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._rooms: dict[int, RelayRoom] = {}
        self._routes: dict[tuple[str, int], tuple[int, int]] = {}
        self.started_at = 0.0
        self.datagrams = 0
        self.rejected = 0
        self.last_error = ""

    # -- lifecycle -------------------------------------------------------

    def open(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind, self.requested_port))
        sock.settimeout(0.2)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self.started_at = self.clock()
        return self.port

    def start(self) -> int:
        if self._sock is not None:
            return self.port
        self.open()
        self._thread = threading.Thread(target=self._loop,
                                        name="mkdx-gn-relay", daemon=True)
        self._thread.start()
        return self.port

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    # -- room registration (called by the authority) ---------------------

    def register_room(self, room_id: int, key: bytes, capacity: int) -> None:
        with self._lock:
            if len(self._rooms) >= MAX_ROOMS and room_id not in self._rooms:
                raise GnError("too_many_rooms", "room table is full")
            self._rooms[room_id] = RelayRoom(room_id=room_id, key=bytes(key),
                                             capacity=int(capacity))

    def close_room(self, room_id: int) -> None:
        with self._lock:
            room = self._rooms.pop(room_id, None)
            if room is None:
                return
            for member in room.members.values():
                self._routes.pop(member.addr, None)

    def room_snapshot(self, room_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            room = self._rooms.get(room_id)
            return None if room is None else room.snapshot()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "bind": self.bind,
                "port": self.port,
                "datagrams": self.datagrams,
                "rejected": self.rejected,
                "rooms": [room.snapshot()
                          for room in sorted(self._rooms.values(),
                                             key=lambda r: r.room_id)],
            }

    # -- receive loop ----------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(MAX_TUNNEL_DATAGRAM)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self._handle(data, addr)
            except Exception as exc:  # noqa: BLE001 - a relay must not die
                self.last_error = "%s: %s" % (type(exc).__name__, exc)
                LOGGER.debug("relay datagram rejected: %s", self.last_error)

    def _handle(self, data: bytes, addr: tuple[str, int]) -> None:
        self.datagrams += 1
        ttype, room_id, extra, payload = TunnelCodec.decode(data)
        with self._lock:
            room = self._rooms.get(room_id)

        if ttype == TUNNEL_TYPE_HELLO:
            if room is None:
                self._reply(TunnelCodec.ack(room_id, TUNNEL_ERR_ROOM, 0xFF, 0),
                            addr)
                self.rejected += 1
                return
            if not hmac.compare_digest(payload, room.key):
                self._reply(TunnelCodec.ack(room_id, TUNNEL_ERR_KEY, 0xFF, 0),
                            addr)
                self.rejected += 1
                return
            with self._lock:
                tag = struct.unpack("!I", secrets.token_bytes(4))[0]
                slot = self._slot_for(room, addr)
                member = room.members.get(slot)
                if member is None and len(room.members) >= room.capacity:
                    # A silent member (no BYE, no frames) is reclaimed for a
                    # rejoin instead of answering "room full" forever.
                    stale = [m for m in room.members.values()
                             if self.clock() - m.last_seen
                             > TUNNEL_STALE_SECONDS]
                    if stale:
                        victim = min(stale, key=lambda m: m.last_seen)
                        room.members.pop(victim.slot, None)
                        self._routes.pop(victim.addr, None)
                        room.dropped += 1
                        LOGGER.info("gn relay reclaim room=%08x slot=%d "
                                    "silent=%.1fs", room_id, victim.slot,
                                    self.clock() - victim.last_seen)
                    else:
                        self._reply(TunnelCodec.ack(room_id, TUNNEL_ERR_FULL,
                                                    0xFF, 0), addr)
                        self.rejected += 1
                        return
                    slot = self._slot_for(room, addr)
                    member = room.members.get(slot)
                if member is None:
                    if len(room.members) >= room.capacity:
                        self._reply(TunnelCodec.ack(room_id, TUNNEL_ERR_FULL,
                                                    0xFF, 0), addr)
                        self.rejected += 1
                        return
                    member = RelayMember(addr=addr, slot=slot, tag=tag,
                                         joined_at=self.clock(),
                                         last_seen=self.clock())
                    room.members[slot] = member
                    self._routes[addr] = (room_id, slot)
                else:
                    if member.addr != addr:
                        # Keep the address the member last proved it owns.
                        self._routes.pop(member.addr, None)
                        member.addr = addr
                        member.tag = tag
                        self._routes[addr] = (room_id, slot)
                    member.last_seen = self.clock()
                member_count = len(room.members)
            self._reply(TunnelCodec.ack(room_id, TUNNEL_OK, slot, tag), addr)
            LOGGER.info("gn relay hello room=%08x slot=%d from=%s members=%d",
                        room_id, slot, addr, member_count)
            return

        with self._lock:
            route = self._routes.get(addr)
        if route is None or route[0] != room_id or room is None:
            self.rejected += 1
            if ttype == TUNNEL_TYPE_PING:
                self._reply(TunnelCodec.ack(room_id, TUNNEL_ERR_ROOM, 0xFF, 0),
                            addr)
            return

        if ttype == TUNNEL_TYPE_PING:
            self._reply(TunnelCodec.pong(
                room_id, payload[:8],
                struct.unpack("!Q", payload[8:16])[0]), addr)
            return

        if ttype == TUNNEL_TYPE_BYE:
            with self._lock:
                member = room.members.pop(route[1], None)
                self._routes.pop(addr, None)
            if member is not None:
                LOGGER.info("gn relay bye room=%08x slot=%d", room_id, route[1])
            return

        if ttype == TUNNEL_TYPE_VOICE:
            if not payload:
                return
            # ``payload`` starts with the slot the sender put on the wire; the
            # relay always stamps its own route slot instead and forwards only
            # the opaque audio bytes.
            audio = payload[1:]
            if not audio:
                return
            with self._lock:
                member = room.members.get(route[1])
                if member is None:
                    return
                member.voices_in += 1
                member.last_seen = self.clock()
                room.voices_in += 1
                room.voice_bytes_in += len(audio)
                targets = [other.addr for slot, other in room.members.items()
                           if slot != route[1]]
                room.voices_out += len(targets)
                room.voice_bytes_out += len(audio) * len(targets)
            wire = TunnelCodec.voice(room_id, extra, route[1], audio)
            for target in targets:
                self._send(wire, target)
            return

        if ttype != TUNNEL_TYPE_DATA:
            self.rejected += 1
            return

        if not payload:
            return
        with self._lock:
            member = room.members.get(route[1])
            if member is None:
                return
            member.frames_in += 1
            member.last_seen = self.clock()
            room.frames_in += 1
            room.bytes_in += len(payload)
            targets = [other.addr for slot, other in room.members.items()
                       if slot != route[1]]
            room.frames_out += len(targets)
            room.bytes_out += len(payload) * len(targets)
        wire = TunnelCodec.data(room_id, extra, payload)
        for target in targets:
            self._send(wire, target)

    def _slot_for(self, room: RelayRoom, addr: tuple[str, int]) -> int:
        for slot, member in room.members.items():
            if member.addr == addr:
                return slot
        for slot in range(SLOT_COUNT):
            if slot not in room.members:
                return slot
        return 0xFF

    def _reply(self, data: bytes, addr: tuple[str, int]) -> None:
        self._send(data, addr)

    def _send(self, data: bytes, addr: tuple[str, int]) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            sock.sendto(data, addr)
        except OSError as exc:
            self.last_error = str(exc)


# ---------------------------------------------------------------------------
# room authority
# ---------------------------------------------------------------------------


@dataclass
class PeerIdentity:
    peer_id: str
    secret: str
    display_name: str
    created_at: float
    last_seen: float


@dataclass
class Ticket:
    ticket_id: str
    peer_id: str
    mode: str
    cc: int
    course: str
    capacity: int
    region: str
    cabinet_serial: str
    created_at: float
    state: str = "waiting"
    room_id: int = 0
    nearby: bool = True
    voice_port: int = 0


@dataclass
class RoomMember:
    peer_id: str
    slot: int
    display_name: str
    cabinet_serial: str
    endpoint: str
    joined_at: float
    last_seen: float
    ready: bool = False
    sel: int = -1
    sub: int = -1
    results_position: int = 0
    finish_time_ms: int = 0
    disconnected: bool = False
    requeued: bool = False
    voice_port: int = 0
    rejoin_count: int = 0
    late_results: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Room:
    room_id: int
    key: bytes
    group: int
    capacity: int
    mode: str
    cc: int
    course: str
    region: str
    created_at: float
    members: dict[int, RoomMember] = field(default_factory=dict)
    round: int = 1
    state: str = "forming"
    started_at: float = 0.0
    finished_at: float = 0.0
    closed_at: float = 0.0
    history: list[dict[str, Any]] = field(default_factory=list)
    commit: Optional[dict[str, Any]] = None
    chat: list[dict[str, Any]] = field(default_factory=list)
    chat_seq: int = 0
    chat_ids: dict[tuple[str, str], int] = field(default_factory=dict)

    def snapshot(self) -> dict[str, Any]:
        return {
            "room_id": "%08x" % self.room_id,
            "room_id_int": self.room_id,
            "group": self.group,
            "capacity": self.capacity,
            "mode": self.mode,
            "cc": self.cc,
            "course": self.course,
            "region": self.region,
            "round": self.round,
            "state": self.state,
            "created_at": round(self.created_at, 6),
            "started_at": round(self.started_at, 6),
            "finished_at": round(self.finished_at, 6),
            "members": [
                {
                    "peer_id": member.peer_id,
                    "slot": member.slot,
                    "display_name": member.display_name,
                    "cabinet_serial": member.cabinet_serial,
                    "endpoint": member.endpoint,
                    "ready": member.ready,
                    "sel": member.sel,
                    "sub": member.sub,
                    "results_position": member.results_position,
                    "finish_time_ms": member.finish_time_ms,
                    "disconnected": member.disconnected,
                    "requeued": member.requeued,
                    "voice_port": member.voice_port,
                    "rejoin_count": member.rejoin_count,
                    "late_results": list(member.late_results[-32:]),
                    "last_seen": round(member.last_seen, 6),
                }
                for member in sorted(self.members.values(),
                                     key=lambda m: m.slot)
            ],
            "connected": sum(1 for m in self.members.values()
                             if not m.disconnected),
            "commit": self.commit,
            # The log itself is paged by ``chat-history``; a full copy in every
            # heartbeat would grow the control datagram without a purpose.
            "chat_seq": self.chat_seq,
            # A long session keeps its full history in memory; a control reply
            # carries a bounded window so the datagram stays small.
            "history": list(self.history[-32:]),
        }

    def participant_table(self) -> list[dict[str, Any]]:
        """The table the agent distributes to the cabinet.

        ``voice_port`` is ours: the host overlay binds it and peers send Opus
        datagrams there.  The guest never sees this table.
        """
        rows = []
        for member in sorted(self.members.values(), key=lambda m: m.slot):
            if member.disconnected:
                continue
            rows.append({
                "peer_id": member.peer_id,
                "slot": member.slot,
                "display_name": member.display_name,
                "virtual_ip": "%s%d" % (ROOM_SUBNET_PREFIX,
                                        FIRST_MEMBER_OCTET + member.slot),
                "voice_port": member.voice_port,
            })
        return rows


class RoomAuthority:
    """Queue, preference grouping, room/slot allocation and round lifecycle.

    All state is in memory: a room is a live LAN segment, not a saved record.
    The account/profile plane owns durable state; room ids are single-use.
    """

    def __init__(self, relay: Optional[GnRelay] = None,
                 clock: Callable[[], float] = time.monotonic,
                 queue_ttl: float = DEFAULT_QUEUE_TTL,
                 member_ttl: float = DEFAULT_MEMBER_TTL,
                 peer_ttl: float = DEFAULT_PEER_TTL,
                 room_ttl: float = DEFAULT_ROOM_TTL,
                 nearby_grace: float = 0.0):
        self.relay = relay
        self.clock = clock
        self.queue_ttl = queue_ttl
        self.member_ttl = member_ttl
        self.peer_ttl = peer_ttl
        self.room_ttl = room_ttl
        # Seconds the oldest ticket waits for nearby peers before a room may be
        # filled with distant ones.  0 forms as soon as capacity is reached.
        self.nearby_grace = max(0.0, float(nearby_grace))
        self._lock = threading.RLock()
        self._peers: dict[str, PeerIdentity] = {}
        self._tickets: dict[str, Ticket] = {}
        self._rooms: dict[int, Room] = {}
        self._next_group = 0
        self._events: list[dict[str, Any]] = []
        self.relay_host = "127.0.0.1"
        self.relay_port = 0

    # -- peers -----------------------------------------------------------

    def register_peer(self, peer_id: str, secret: str,
                      display_name: str = "") -> PeerIdentity:
        if not peer_id or len(peer_id) > 64:
            raise GnError("bad_peer_id", "peer_id must be 1..64 characters")
        if not secret or len(secret) < 16:
            raise GnError("bad_secret", "peer secret must be at least 16 characters")
        now = self.clock()
        with self._lock:
            existing = self._peers.get(peer_id)
            if existing is not None:
                if not hmac.compare_digest(existing.secret, secret):
                    raise GnError("peer_conflict",
                                  "peer_id is already registered with a "
                                  "different secret")
                existing.last_seen = now
                if display_name:
                    existing.display_name = display_name
                return existing
            identity = PeerIdentity(peer_id=peer_id, secret=secret,
                                    display_name=display_name or peer_id,
                                    created_at=now, last_seen=now)
            self._peers[peer_id] = identity
            self._event("peer-register", peer_id=peer_id)
            return identity

    def _auth(self, peer_id: str, secret: str) -> PeerIdentity:
        identity = self._peers.get(peer_id)
        if identity is None:
            raise GnError("unknown_peer", "peer_id is not registered")
        if not hmac.compare_digest(identity.secret, secret):
            raise GnError("bad_credentials", "peer secret does not match")
        identity.last_seen = self.clock()
        return identity

    # -- queue -----------------------------------------------------------

    def queue(self, peer_id: str, secret: str, *, mode: str = "world",
              cc: int = 150, course: str = "random", capacity: int = 4,
              region: str = "", cabinet_serial: str = "",
              display_name: str = "", nearby: bool = True,
              voice_port: int = 0) -> dict[str, Any]:
        identity = self._auth(peer_id, secret)
        if capacity not in (2, 4):
            raise GnError("bad_capacity", "capacity must be 2 or 4")
        if cc not in (50, 100, 150, 200):
            raise GnError("bad_cc", "cc must be 50, 100, 150 or 200")
        mode = (mode or "world").strip().lower()
        if mode not in ("world", "lan", "internet"):
            raise GnError("bad_mode", "mode must be world, lan or internet")
        course = (course or "random").strip().lower()
        region = (region or "").strip().upper()
        if not 0 <= int(voice_port) <= 65535:
            raise GnError("bad_voice_port", "voice_port must be 0..65535")
        now = self.clock()
        with self._lock:
            self._expire(now)
            for ticket in self._tickets.values():
                if ticket.peer_id != peer_id:
                    continue
                if (ticket.mode, ticket.cc, ticket.course,
                        ticket.capacity, ticket.region, ticket.nearby) != (
                        mode, cc, course, capacity, region, bool(nearby)):
                    continue
                if ticket.state == "waiting":
                    # Idempotent retry: same preference key keeps the ticket.
                    return self._ticket_reply(ticket, identity)
                if ticket.state == "matched" and ticket.room_id:
                    room = self._rooms.get(ticket.room_id)
                    if room is not None and room.state in ("forming", "started",
                                                           "finished"):
                        # A match that already completed: re-queueing must not
                        # mint a second ticket for the same peer.
                        return self._ticket_reply(ticket, identity)
            live_room = self.room_for_peer(peer_id)
            if live_room is not None and live_room.state in (
                    "forming", "started", "finished"):
                # A member that is still in a room cannot open a second
                # matchmaking ticket; it requeues or leaves instead.
                ticket = next((t for t in self._tickets.values()
                               if t.peer_id == peer_id
                               and t.room_id == live_room.room_id), None)
                if ticket is not None:
                    return self._ticket_reply(ticket, identity)
                raise GnError("already_in_room",
                              "peer is still a member of a room")
            for ticket in self._tickets.values():
                if ticket.peer_id == peer_id and ticket.state == "waiting":
                    raise GnError("already_queued",
                                  "peer already has a waiting ticket with "
                                  "different preferences")
            ticket = Ticket(
                ticket_id=secrets.token_hex(6),
                peer_id=peer_id,
                mode=mode,
                cc=cc,
                course=course,
                capacity=capacity,
                region=region,
                cabinet_serial=cabinet_serial,
                created_at=now,
                nearby=bool(nearby),
                voice_port=int(voice_port),
            )
            self._tickets[ticket.ticket_id] = ticket
            identity.display_name = display_name or identity.display_name
            self._event("queue", peer_id=peer_id, ticket=ticket.ticket_id,
                        mode=mode, cc=cc, course=course, capacity=capacity,
                        region=region, nearby=bool(nearby))
            self._form_room(now)
            return self._ticket_reply(ticket, identity)

    def _ticket_reply(self, ticket: Ticket,
                      identity: PeerIdentity) -> dict[str, Any]:
        reply: dict[str, Any] = {
            "ok": True,
            "ticket": ticket.ticket_id,
            "state": ticket.state,
            "queue_position": self._queue_position(ticket),
            "waiting_count": sum(1 for t in self._tickets.values()
                                 if t.state == "waiting"
                                 and self._prefs_key(t) == self._prefs_key(ticket)),
        }
        if ticket.room_id:
            room = self._rooms.get(ticket.room_id)
            if room is not None:
                reply["room"] = room.snapshot()
                reply["you"] = self._member_view(room, ticket.peer_id)
        return reply

    def _queue_position(self, ticket: Ticket) -> int:
        waiting = sorted(
            (t for t in self._tickets.values() if t.state == "waiting"
             and self._prefs_key(t) == self._prefs_key(ticket)),
            key=lambda t: t.created_at,
        )
        for index, item in enumerate(waiting, start=1):
            if item.ticket_id == ticket.ticket_id:
                return index
        return 0

    @staticmethod
    def _prefs_key(ticket: Ticket) -> tuple[Any, ...]:
        if ticket.nearby:
            # Nearby priority: regions share a pool and distance decides who
            # fills the room first.
            return (ticket.mode, ticket.cc, ticket.course, ticket.capacity,
                    ticket.nearby)
        # A strict queue keeps the old region shard.
        return (ticket.mode, ticket.cc, ticket.course, ticket.capacity,
                ticket.nearby, ticket.region)

    def _form_room(self, now: float) -> None:
        waiting = sorted(
            (t for t in self._tickets.values() if t.state == "waiting"),
            key=lambda t: t.created_at,
        )
        by_key: dict[tuple[Any, ...], list[Ticket]] = {}
        for ticket in waiting:
            by_key.setdefault(self._prefs_key(ticket), []).append(ticket)
        for key, tickets in by_key.items():
            capacity = key[3]
            while len(tickets) >= capacity:
                # The oldest remaining ticket is the anchor: same-region peers
                # first, then the known-neighbour order, then unclassified.
                # Ties stay in queue order, so the observable slot order is
                # unchanged when every region is empty.
                anchor = tickets[0].region
                tickets[:] = sorted(
                    tickets,
                    key=lambda t: (region_distance(anchor, t.region),
                                   t.created_at),
                )
                if self.nearby_grace > 0.0:
                    # Prefer a full nearby set; fall back to distant peers only
                    # after the oldest ticket has waited out the grace.
                    near = [t for t in tickets
                            if region_distance(anchor, t.region) <= 1]
                    if (len(near) < capacity
                            and now - tickets[0].created_at
                            < self.nearby_grace):
                        break
                group = tickets[:capacity]
                del tickets[:capacity]
                self._create_room(group, now)

    def _create_room(self, tickets: list[Ticket], now: float) -> Room:
        room_id = self._allocate_room_id()
        group = self._allocate_group()
        key = secrets.token_bytes(16)
        first = tickets[0]
        room = Room(room_id=room_id, key=key, group=group,
                    capacity=first.capacity, mode=first.mode, cc=first.cc,
                    course=first.course, region=first.region, created_at=now)
        for slot, ticket in enumerate(tickets):
            identity = self._peers[ticket.peer_id]
            room.members[slot] = RoomMember(
                peer_id=ticket.peer_id,
                slot=slot,
                display_name=identity.display_name,
                cabinet_serial=ticket.cabinet_serial,
                endpoint="",
                joined_at=now,
                last_seen=now,
                ready=True,
                voice_port=ticket.voice_port,
            )
            ticket.state = "matched"
            ticket.room_id = room_id
        self._rooms[room_id] = room
        if self.relay is not None:
            self.relay.register_room(room_id, key, room.capacity)
        self._event("room-formed", room_id="%08x" % room_id,
                    group=group, capacity=room.capacity,
                    regions=[t.region for t in tickets],
                    members=[m.peer_id for m in room.members.values()])
        return room

    def _allocate_room_id(self) -> int:
        for _ in range(64):
            candidate = int.from_bytes(secrets.token_bytes(ROOM_ID_BYTES), "big")
            if candidate and candidate not in self._rooms:
                return candidate
        raise GnError("room_id_exhausted", "could not allocate a room id")

    def _allocate_group(self) -> int:
        used = {room.group for room in self._rooms.values()
                if room.state in ("forming", "started")}
        for _ in range(256):
            group = self._next_group & 0xFF
            self._next_group = (self._next_group + 1) & 0xFF
            if group not in used:
                return group
        raise GnError("group_exhausted", "all 256 LAN groups are in use")

    def _close_room(self, room: Room, now: float) -> None:
        """Retire a room: no lookups match it and its relay table goes too."""
        if room.state == "closed":
            return
        room.state = "closed"
        room.closed_at = now
        if self.relay is not None:
            self.relay.close_room(room.room_id)
        self._event("room-closed", room_id="%08x" % room.room_id)

    # -- room operations -------------------------------------------------

    def room_for_peer(self, peer_id: str) -> Optional[Room]:
        """The live room of ``peer_id``; a closed room never matches.

        One peer identity can appear in several rooms across sessions: the
        peer seed is stable, while a finished/closed room stays in the table
        until its TTL.  Prefer a room where the peer is still connected, then
        the newest one, so a reused identity resolves the running session
        instead of a dead membership.
        """
        best: Optional[Room] = None
        best_rank: tuple[int, float, int] = (-1, 0.0, 0)
        for room in self._rooms.values():
            if room.state == "closed":
                continue
            member = room.members.get(self._slot_of(room, peer_id))
            if member is None:
                continue
            rank = (0 if member.disconnected else 1,
                    room.created_at, room.room_id)
            if best is None or rank > best_rank:
                best, best_rank = room, rank
        return best

    def get_room(self, room_id: int | str) -> Optional[Room]:
        if isinstance(room_id, str):
            try:
                room_id = int(room_id, 16)
            except ValueError:
                return None
        return self._rooms.get(room_id)

    def _member_view(self, room: Room, peer_id: str) -> dict[str, Any]:
        member = room.members.get(self._slot_of(room, peer_id))
        if member is None:
            return {}
        view = {
            "peer_id": member.peer_id,
            "slot": member.slot,
            "group": room.group,
            "virtual_ip": "%s%d" % (ROOM_SUBNET_PREFIX,
                                    FIRST_MEMBER_OCTET + member.slot),
            "room_id": "%08x" % room.room_id,
            "round": room.round,
            "participants": room.participant_table(),
        }
        # A rejoined member in a finished round still needs the tunnel to
        # reach the next round, so credentials follow the room, not the round
        # state (a closed room never returns a view).
        if room.state in ("forming", "started", "finished") \
                and self.relay is not None:
            view["relay"] = {
                "host": self.relay_host,
                "port": self.relay_port,
                "room_id": "%08x" % room.room_id,
                "key": room.key.hex(),
            }
        return view

    @staticmethod
    def _slot_of(room: Room, peer_id: str) -> int:
        for slot, member in room.members.items():
            if member.peer_id == peer_id:
                return slot
        return -1

    def heartbeat(self, peer_id: str, secret: str, room_id: str = "",
                  sel: int = -1, sub: int = -1) -> dict[str, Any]:
        identity = self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            self._expire(now)
            self._form_room(now)
            room = self.get_room(room_id) if room_id else self.room_for_peer(peer_id)
            if room is None:
                ticket = next(
                    (t for t in self._tickets.values()
                     if t.peer_id == peer_id and t.state == "waiting"), None)
                if ticket is not None:
                    # The peer is queued but the group is not complete yet.
                    # This is a normal poll result, not an error.
                    return {"ok": True, "state": "waiting",
                            "ticket": ticket.ticket_id,
                            "queue_position": self._queue_position(ticket),
                            "room": None, "you": {}}
                raise GnError("no_room", "peer is not in a room")
            slot = self._slot_of(room, peer_id)
            member = room.members.get(slot)
            if member is None:
                raise GnError("not_a_member", "peer is not a member of this room")
            if member.disconnected:
                raise GnError("disconnected", "member was dropped from the room")
            member.last_seen = now
            if sel >= 0:
                member.sel = int(sel)
            if sub >= 0:
                member.sub = int(sub)
            identity.last_seen = now
            reply = {
                "ok": True,
                "state": room.state,
                "round": room.round,
                "commit": room.commit,
                "room": room.snapshot(),
                "you": self._member_view(room, peer_id),
            }
            if room.state == "forming" and len(room.members) >= 2:
                reply["all_ready"] = all(not m.disconnected for m in
                                         room.members.values())
            return reply

    def start(self, peer_id: str, secret: str, room_id: str,
              sel: int = -1) -> dict[str, Any]:
        """Mark a round started.  The guest's own matching scene drives it."""
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            if peer_id not in {m.peer_id for m in room.members.values()}:
                raise GnError("not_a_member", "peer is not a member of this room")
            if room.state == "forming":
                room.state = "started"
                room.started_at = now
                self._event("room-started", room_id="%08x" % room.room_id,
                            round=room.round, sel=sel)
            return {"ok": True, "room": room.snapshot()}

    def results(self, peer_id: str, secret: str, room_id: str,
                position: int, finish_time_ms: int = 0,
                round_number: int | None = None) -> dict[str, Any]:
        """Record one member's result for a round (idempotent, exactly-once).

        A round commits exactly once: the first time every still-connected
        member has reported.  Members that dropped before reporting are
        included as ``dnf``; reported positions are normalised into a
        permutation, so a 4-cabinet race with the leader gone still produces
        ``1..3`` rather than a conflict.  A late result for an already
        committed round is acknowledged and recorded on the member, but it
        never moves a position or re-commits the round.
        """
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            slot = self._slot_of(room, peer_id)
            member = room.members.get(slot)
            if member is None:
                raise GnError("not_a_member", "peer is not a member of this room")
            if member.disconnected:
                raise GnError("disconnected", "member was dropped from the room")
            count = room.capacity
            if not 1 <= int(position) <= count:
                raise GnError("bad_position", "position is outside 1..capacity")
            if round_number is not None and int(round_number) != room.round:
                late = self._late_result(room, member, int(round_number),
                                         int(position), int(finish_time_ms), now)
                if late is not None:
                    return late
                raise GnError("round_closed",
                              "the result belongs to a closed round")
            if member.results_position:
                if member.results_position != int(position):
                    raise GnError("result_conflict",
                                  "a different position was already recorded")
                return {"ok": True, "complete": room.state == "finished",
                        "commit": room.commit, "room": room.snapshot()}
            if room.commit is not None and room.commit["round"] == room.round:
                # The round was committed while this member was away; keep the
                # result on the member as evidence, but do not rewrite history.
                previous = next(
                    (row for row in member.late_results
                     if row["round"] == room.round), None)
                if previous is not None:
                    if (previous["reported_position"] != int(position)
                            or previous["finish_time_ms"]
                            != int(finish_time_ms)):
                        raise GnError("result_conflict",
                                      "a different late result was already "
                                      "recorded")
                    return {"ok": True, "complete": True, "late": True,
                            "accepted": False, "commit": room.commit,
                            "room": room.snapshot()}
                member.late_results.append({
                    "round": room.round, "reported_position": int(position),
                    "finish_time_ms": int(finish_time_ms),
                    "commit_id": room.commit["commit_id"],
                    "at": round(now, 6),
                })
                return {"ok": True, "complete": True, "late": True,
                        "commit": room.commit, "room": room.snapshot()}
            member.results_position = int(position)
            member.finish_time_ms = int(finish_time_ms)
            member.last_seen = now
            connected = [m for m in room.members.values() if not m.disconnected]
            complete = bool(connected) and all(m.results_position
                                               for m in connected)
            if complete and room.state == "started":
                self._commit_round(room, now, "finished")
            return {"ok": True, "complete": room.state == "finished",
                    "commit": room.commit, "room": room.snapshot()}

    def _late_result(self, room: Room, member: RoomMember, round_number: int,
                     position: int, finish_time_ms: int,
                     now: float) -> Optional[dict[str, Any]]:
        """Acknowledge a result for an older round; never merge it."""
        commit = room.commit
        if commit is None or commit["round"] != round_number:
            return None
        entry = next((row for row in commit["results"]
                      if row["peer_id"] == member.peer_id), None)
        already = next((row for row in member.late_results
                        if row["round"] == round_number), None)
        if already is not None and (
                already["reported_position"] != position
                or already["finish_time_ms"] != finish_time_ms):
            raise GnError("result_conflict",
                          "a different late result was already recorded")
        if already is None:
            member.late_results.append({
                "round": round_number, "reported_position": position,
                "finish_time_ms": finish_time_ms,
                "commit_id": commit["commit_id"], "at": round(now, 6)})
        return {"ok": True, "complete": True, "late": True, "accepted": False,
                "commit": commit, "committed": entry, "room": room.snapshot()}

    def _commit_round(self, room: Room, now: float, state: str) -> dict[str, Any]:
        """Write the round's single commit record and return it."""
        reported = [m for m in room.members.values() if m.results_position]
        unreported = [m for m in room.members.values() if not m.results_position]
        ranked = sorted(reported, key=lambda m: (m.results_position,
                                                 m.finish_time_ms or 1 << 62,
                                                 m.slot))
        rows: list[dict[str, Any]] = []
        for place, member in enumerate(ranked, start=1):
            rows.append({
                "slot": member.slot,
                "peer_id": member.peer_id,
                "display_name": member.display_name,
                "reported_position": member.results_position,
                "position": place,
                "finish_time_ms": member.finish_time_ms,
                "status": "finished",
            })
        for member in sorted(unreported, key=lambda m: m.slot):
            rows.append({
                "slot": member.slot,
                "peer_id": member.peer_id,
                "display_name": member.display_name,
                "reported_position": 0,
                "position": 0,
                "finish_time_ms": 0,
                "status": "dnf",
            })
        duplicate = len({m.results_position for m in reported}) != len(reported)
        digest = hashlib.sha256()
        digest.update(("%08x:%d:" % (room.room_id, room.round)).encode("ascii"))
        for row in sorted(rows, key=lambda r: r["slot"]):
            digest.update(("%d:%d:%s;" % (row["slot"], row["position"],
                                          row["status"])).encode("ascii"))
        commit = {
            "commit_id": digest.hexdigest()[:16],
            "round": room.round,
            "state": state,
            "at": round(now, 6),
            "exactly_once": True,
            "normalised": True,
            "duplicate_positions": duplicate,
            "connected": sum(1 for m in room.members.values()
                             if not m.disconnected),
            "results": rows,
        }
        room.commit = commit
        room.state = "finished"
        room.finished_at = now
        room.history.append({
            "round": room.round,
            "state": state,
            "at": round(now, 6),
            "commit_id": commit["commit_id"],
            "results": rows,
        })
        self._event("round-committed", room_id="%08x" % room.room_id,
                    round=room.round, commit_id=commit["commit_id"],
                    state=state)
        return commit

    def requeue(self, peer_id: str, secret: str, room_id: str) -> dict[str, Any]:
        """Ready the room for the next round (all connected members must ask).

        The room keeps its slots, group and key so the cabinets stay on the
        same segment; the round counter advances and the per-round fields are
        cleared.  A member that disconnects during the round is not expected
        to requeue; a member that rejoined is.
        """
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            slot = self._slot_of(room, peer_id)
            member = room.members.get(slot)
            if member is None:
                raise GnError("not_a_member", "peer is not a member of this room")
            if member.disconnected:
                raise GnError("disconnected", "member was dropped from the room")
            if room.state == "started":
                raise GnError("round_active", "the round has not finished")
            if room.commit is None or room.commit["round"] != room.round:
                raise GnError("round_active", "the round has not been committed")
            member.requeued = True
            member.last_seen = now
            connected = [m for m in room.members.values() if not m.disconnected]
            if all(m.requeued for m in connected) and room.state == "finished":
                self._next_round(room, now)
            reply = {"ok": True, "round": room.round, "state": room.state,
                     "commit": room.commit,
                     "room": room.snapshot(),
                     "you": self._member_view(room, peer_id)}
            reply["waiting"] = [m.peer_id for m in connected if not m.requeued]
            return reply

    def _next_round(self, room: Room, now: float) -> None:
        room.round += 1
        room.state = "forming"
        room.finished_at = 0.0
        for member in room.members.values():
            member.results_position = 0
            member.finish_time_ms = 0
            member.sel = -1
            member.sub = -1
            member.requeued = False
            member.ready = not member.disconnected
        room.history.append({"round": room.round, "state": "forming",
                             "at": round(now, 6)})
        self._event("room-requeue", room_id="%08x" % room.room_id,
                    round=room.round)

    def rejoin(self, peer_id: str, secret: str, room_id: str,
               slot: Optional[int] = None,
               voice_port: int = 0) -> dict[str, Any]:
        """Re-admit a dropped member to the same room and slot.

        The reply carries the room's committed result for the round the member
        missed, so a cabinet that was out during the finish learns the same
        ordering every other member already has (``dnf`` for itself when it
        never reported).  Rejoining never rewrites that commit.
        """
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            if room.state == "closed":
                raise GnError("room_closed", "the room was closed")
            member_slot = self._slot_of(room, peer_id)
            member = room.members.get(member_slot)
            if member is None:
                if slot is None or int(slot) not in room.members:
                    raise GnError("not_a_member",
                                  "peer has no seat in this room; queue again")
                member = room.members[int(slot)]
                if member.peer_id != peer_id:
                    raise GnError("not_a_member",
                                  "that seat belongs to another peer")
                member_slot = int(slot)
            if not member.disconnected:
                # Idempotent: an already-connected member just gets the state.
                return self._rejoin_reply(room, member)
            member.disconnected = False
            member.last_seen = now
            member.requeued = False
            member.rejoin_count += 1
            if int(voice_port) > 0:
                member.voice_port = int(voice_port)
            room.history.append({"round": room.round, "state": "rejoin",
                                 "at": round(now, 6), "slot": member.slot,
                                 "peer_id": peer_id})
            self._event("member-rejoin", room_id="%08x" % room.room_id,
                        round=room.round, peer_id=peer_id, slot=member.slot)
            connected = [m for m in room.members.values() if not m.disconnected]
            if (room.state == "started" and connected
                    and all(m.results_position for m in connected)):
                # The returning member may be the last reporter the round was
                # waiting for; commit with the full set.
                self._commit_round(room, now, "finished")
            return self._rejoin_reply(room, member)

    def _rejoin_reply(self, room: Room, member: RoomMember) -> dict[str, Any]:
        committed = None
        if room.commit is not None:
            committed = next((row for row in room.commit["results"]
                              if row["peer_id"] == member.peer_id), None)
        return {
            "ok": True,
            "rejoined": True,
            "round": room.round,
            "state": room.state,
            "commit": room.commit,
            "committed": committed,
            "room": room.snapshot(),
            "you": self._member_view(room, member.peer_id),
        }

    def disconnect(self, peer_id: str, secret: str, room_id: str,
                   reason: str = "left") -> dict[str, Any]:
        """Drop one member.  The surviving cabinets continue the race."""
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            slot = self._slot_of(room, peer_id)
            member = room.members.get(slot)
            if member is None:
                raise GnError("not_a_member", "peer is not a member of this room")
            if member.disconnected:
                return {"ok": True, "room": room.snapshot(),
                        "commit": room.commit}
            member.disconnected = True
            member.last_seen = now
            room.history.append({"round": room.round, "state": "disconnect",
                                 "at": round(now, 6), "slot": slot,
                                 "peer_id": peer_id, "reason": reason})
            self._event("member-disconnect",
                        room_id="%08x" % room.room_id, round=room.round,
                        peer_id=peer_id, reason=reason)
            connected = [m for m in room.members.values() if not m.disconnected]
            if room.state == "started":
                if not connected:
                    self._commit_round(room, now, "abandoned")
                elif len(connected) < 2:
                    # One cabinet left has no peer to talk to.  The round is
                    # committed as abandoned so a rejoin sees the same record.
                    self._commit_round(room, now, "abandoned")
                elif all(m.results_position for m in connected):
                    # The dropped member was the last one the round waited
                    # for; the survivors' result set is now complete.
                    self._commit_round(room, now, "finished")
            if not connected and room.state in ("forming", "finished"):
                self._close_room(room, now)
            return {"ok": True, "room": room.snapshot(),
                    "commit": room.commit}

    # -- race-scoped chat (ours; peer transport is the room plane) --------

    def chat_send(self, peer_id: str, secret: str, room_id: str,
                  text: str, client_message_id: str = "") -> dict[str, Any]:
        """Append one chat line to the room's bounded, in-memory log."""
        self._auth(peer_id, secret)
        now = self.clock()
        raw = str(text if text is not None else "")
        line = raw.strip()
        if not line:
            raise GnError("empty_message", "text must not be empty")
        if len(line) > MAX_CHAT_CHARS:
            raise GnError("message_too_long",
                          "text must be at most %d characters" % MAX_CHAT_CHARS)
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in line):
            raise GnError("invalid_text",
                          "text must not contain control characters")
        client_id = str(client_message_id or "")
        if len(client_id) > 64:
            raise GnError("bad_client_id", "client_message_id is too long")
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            member = room.members.get(self._slot_of(room, peer_id))
            if member is None:
                raise GnError("not_a_member", "peer is not in this room")
            if member.disconnected:
                raise GnError("disconnected",
                              "rejoin the room before sending chat")
            if room.state == "closed":
                raise GnError("room_closed", "the room was closed")
            if client_id:
                existing_seq = room.chat_ids.get((peer_id, client_id))
                if existing_seq is not None:
                    existing = next((row for row in room.chat
                                     if row["seq"] == existing_seq), None)
                    if existing is not None:
                        if existing["text"] != line:
                            raise GnError(
                                "message_conflict",
                                "this client_message_id was used for "
                                "different text")
                        return {"ok": True, "message": existing,
                                "idempotent": True}
            room.chat_seq += 1
            message = {
                "seq": room.chat_seq,
                "round": room.round,
                "slot": member.slot,
                "peer_id": peer_id,
                "display_name": member.display_name,
                "text": line,
                "at": round(now, 6),
            }
            room.chat.append(message)
            if client_id:
                room.chat_ids[(peer_id, client_id)] = room.chat_seq
            if len(room.chat) > MAX_CHAT_MESSAGES:
                dropped = room.chat[:len(room.chat) - MAX_CHAT_MESSAGES]
                room.chat = room.chat[len(room.chat) - MAX_CHAT_MESSAGES:]
                for row in dropped:
                    for key, seq in list(room.chat_ids.items()):
                        if seq == row["seq"]:
                            del room.chat_ids[key]
            member.last_seen = now
            self._event("chat", room_id="%08x" % room.room_id,
                        round=room.round, seq=message["seq"],
                        peer_id=peer_id)
            return {"ok": True, "message": message, "idempotent": False}

    def chat_history(self, peer_id: str, secret: str, room_id: str,
                     after: int = 0, limit: int = DEFAULT_CHAT_PAGE
                     ) -> dict[str, Any]:
        self._auth(peer_id, secret)
        with self._lock:
            room = self.get_room(room_id)
            if room is None:
                raise GnError("no_room", "unknown room")
            member = room.members.get(self._slot_of(room, peer_id))
            if member is None:
                raise GnError("not_a_member", "peer is not in this room")
            limit = max(1, min(MAX_CHAT_MESSAGES, int(limit)))
            messages = [row for row in room.chat if row["seq"] > int(after)][:limit]
        return {
            "ok": True,
            "round": room.round,
            "messages": messages,
            "count": len(messages),
            "next_after": messages[-1]["seq"] if messages else int(after),
            "history_size": len(room.chat),
        }

    def leave(self, peer_id: str, secret: str) -> dict[str, Any]:
        self._auth(peer_id, secret)
        now = self.clock()
        with self._lock:
            ticket = next((t for t in self._tickets.values()
                           if t.peer_id == peer_id and t.state == "waiting"),
                          None)
            if ticket is not None:
                ticket.state = "cancelled"
                self._event("queue-cancel", peer_id=peer_id,
                            ticket=ticket.ticket_id)
                return {"ok": True, "cancelled": ticket.ticket_id}
            room = self.room_for_peer(peer_id)
            if room is None:
                return {"ok": True, "cancelled": None}
        return self.disconnect(peer_id, secret, "%08x" % room.room_id,
                               reason="leave")

    # -- expiry ----------------------------------------------------------

    def _expire(self, now: float) -> None:
        for ticket in list(self._tickets.values()):
            if ticket.state != "waiting":
                continue
            if now - ticket.created_at > self.queue_ttl:
                ticket.state = "expired"
                self._event("queue-expired", peer_id=ticket.peer_id,
                            ticket=ticket.ticket_id)
        for room in list(self._rooms.values()):
            if room.state == "closed":
                if self.room_ttl <= 0 or now - room.closed_at >= self.room_ttl:
                    del self._rooms[room.room_id]
                    for ticket in self._tickets.values():
                        if (ticket.room_id == room.room_id
                                and ticket.state == "matched"):
                            ticket.state = "expired"
                    self._event("room-purged",
                                room_id="%08x" % room.room_id)
                continue
            changed = False
            for member in list(room.members.values()):
                if member.disconnected:
                    continue
                if now - member.last_seen > self.member_ttl:
                    member.disconnected = True
                    changed = True
                    room.history.append({
                        "round": room.round, "state": "timeout",
                        "at": round(now, 6), "slot": member.slot,
                        "peer_id": member.peer_id})
                    self._event("member-timeout",
                                room_id="%08x" % room.room_id,
                                peer_id=member.peer_id)
            connected = [m for m in room.members.values() if not m.disconnected]
            if changed and room.state == "started":
                if len(connected) < 2 or all(m.results_position
                                             for m in connected):
                    self._commit_round(room, now,
                                       "abandoned" if len(connected) < 2
                                       else "finished")
                connected = [m for m in room.members.values()
                             if not m.disconnected]
            if not connected and room.state in ("forming", "finished"):
                self._close_room(room, now)
        for peer_id, identity in list(self._peers.items()):
            if now - identity.last_seen > self.peer_ttl:
                del self._peers[peer_id]

    # -- snapshots -------------------------------------------------------

    def _event(self, kind: str, **fields: Any) -> None:
        self._events.append({"kind": kind, "at": round(self.clock(), 6),
                             **fields})
        if len(self._events) > 512:
            del self._events[:256]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "service": "mkdx_gn",
                "version": SERVICE_VERSION,
                "peers": sorted(self._peers),
                "tickets": [
                    {"ticket": t.ticket_id, "peer_id": t.peer_id,
                     "state": t.state, "room_id": "%08x" % t.room_id
                     if t.room_id else None}
                    for t in sorted(self._tickets.values(),
                                    key=lambda t: t.created_at)
                ],
                "rooms": [room.snapshot()
                          for room in sorted(self._rooms.values(),
                                             key=lambda r: r.room_id)],
                "events": list(self._events),
                "relay": self.relay.snapshot() if self.relay else None,
            }


# ---------------------------------------------------------------------------
# combined service
# ---------------------------------------------------------------------------


class GnService:
    """The control socket plus (optionally) the relay socket."""

    def __init__(self, bind: str = "127.0.0.1", control_port: int = 0,
                 relay_port: int = 0, *, relay_enabled: bool = True,
                 relay_host: str = "", clock: Callable[[], float] = time.monotonic):
        self.bind = bind
        self.requested_control_port = control_port
        self.relay = GnRelay(bind=bind, port=relay_port, clock=clock) \
            if relay_enabled else None
        self.authority = RoomAuthority(relay=self.relay, clock=clock)
        self.clock = clock
        self.control_port = 0
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._relay_host = relay_host or (
            "127.0.0.1" if bind in ("0.0.0.0", "::", "") else bind)
        self.requests = 0
        self.errors = 0
        self.started_at = 0.0

    def start(self) -> dict[str, Any]:
        if self._sock is not None:
            return self.endpoint()
        if self.relay is not None:
            self.relay.start()
            self.authority.relay_port = self.relay.port
        self.authority.relay_host = self._relay_host
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind, self.requested_control_port))
        sock.settimeout(0.2)
        self._sock = sock
        self.control_port = int(sock.getsockname()[1])
        self.started_at = self.clock()
        self._thread = threading.Thread(target=self._loop,
                                        name="mkdx-gn-control", daemon=True)
        self._thread.start()
        return self.endpoint()

    def endpoint(self) -> dict[str, Any]:
        return {
            "host": self._relay_host,
            "control_port": self.control_port,
            "relay_port": self.relay.port if self.relay is not None else 0,
            "relay_enabled": self.relay is not None,
        }

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self.relay is not None:
            self.relay.stop()

    def _loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(MAX_CONTROL_DATAGRAM)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                reply = self.handle_datagram(data)
            except Exception as exc:  # noqa: BLE001 - never die on one request
                LOGGER.debug("gn control failure: %s", exc)
                continue
            if reply is None:
                continue
            if len(reply) > MAX_CONTROL_DATAGRAM:
                self.errors += 1
                LOGGER.warning("gn control reply is %d bytes; dropped",
                               len(reply))
                continue
            try:
                sock.sendto(reply, addr)
            except OSError:
                pass

    def handle_datagram(self, data: bytes) -> Optional[bytes]:
        self.requests += 1
        try:
            request = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.errors += 1
            return _control_reply({}, "bad_json", "request is not JSON")
        if not isinstance(request, dict):
            self.errors += 1
            return _control_reply({}, "bad_request", "request must be an object")
        if int(request.get("v", 0)) != CONTROL_VERSION:
            self.errors += 1
            return _control_reply(request, "bad_version", "unsupported version")
        op = str(request.get("op", ""))
        try:
            payload = self.dispatch(op, request)
        except GnError as exc:
            self.errors += 1
            return _control_reply(request, exc.code, exc.message)
        except (KeyError, TypeError, ValueError) as exc:
            self.errors += 1
            return _control_reply(request, "bad_arguments", str(exc))
        reply = {"ok": True}
        reply.update(payload)
        return _control_reply(request, None, None, **reply)

    def dispatch(self, op: str, request: dict[str, Any]) -> dict[str, Any]:
        auth = self.authority
        if op == "register":
            identity = auth.register_peer(
                str(request.get("peer_id", "")),
                str(request.get("secret", "")),
                str(request.get("display_name", "")),
            )
            return {
                "peer_id": identity.peer_id,
                "display_name": identity.display_name,
                "endpoint": {k: v for k, v in self.endpoint().items()
                             if k != "host"},
            }
        if op == "queue":
            return auth.queue(
                str(request["peer_id"]), str(request["secret"]),
                mode=str(request.get("mode", "world")),
                cc=int(request.get("cc", 150)),
                course=str(request.get("course", "random")),
                capacity=int(request.get("capacity", 4)),
                region=str(request.get("region", "")),
                cabinet_serial=str(request.get("cabinet_serial", "")),
                display_name=str(request.get("display_name", "")),
                nearby=bool(request.get("nearby", True)),
                voice_port=int(request.get("voice_port", 0)),
            )
        if op in ("poll", "heartbeat"):
            return auth.heartbeat(
                str(request["peer_id"]), str(request["secret"]),
                str(request.get("room_id", "")),
                sel=int(request.get("sel", -1)),
                sub=int(request.get("sub", -1)),
            )
        if op == "start":
            return auth.start(str(request["peer_id"]),
                              str(request["secret"]),
                              str(request["room_id"]),
                              sel=int(request.get("sel", -1)))
        if op == "results":
            round_number = request.get("round")
            return auth.results(
                str(request["peer_id"]), str(request["secret"]),
                str(request["room_id"]),
                int(request["position"]),
                int(request.get("finish_time_ms", 0)),
                None if round_number is None else int(round_number),
            )
        if op == "requeue":
            return auth.requeue(str(request["peer_id"]),
                                str(request["secret"]),
                                str(request["room_id"]))
        if op == "rejoin":
            return auth.rejoin(str(request["peer_id"]),
                               str(request["secret"]),
                               str(request["room_id"]),
                               None if request.get("slot") is None
                               else int(request["slot"]),
                               int(request.get("voice_port", 0)))
        if op == "chat":
            return auth.chat_send(str(request["peer_id"]),
                                  str(request["secret"]),
                                  str(request["room_id"]),
                                  str(request.get("text", "")),
                                  str(request.get("client_message_id", "")))
        if op in ("chat-history", "chat_history"):
            return auth.chat_history(str(request["peer_id"]),
                                     str(request["secret"]),
                                     str(request["room_id"]),
                                     int(request.get("after", 0)),
                                     int(request.get("limit",
                                                     DEFAULT_CHAT_PAGE)))
        if op == "disconnect":
            return auth.disconnect(str(request["peer_id"]),
                                   str(request["secret"]),
                                   str(request["room_id"]),
                                   reason=str(request.get("reason", "left")))
        if op == "leave":
            return auth.leave(str(request["peer_id"]),
                              str(request["secret"]))
        if op == "status":
            if request.get("peer_id"):
                auth._auth(str(request["peer_id"]), str(request["secret"]))
            room = auth.get_room(str(request.get("room_id", "")))
            return {"room": room.snapshot() if room else None,
                    "service": auth.snapshot()}
        if op == "rooms":
            return {"rooms": [room.snapshot()
                              for room in sorted(auth._rooms.values(),
                                                 key=lambda r: r.room_id)]}
        raise GnError("unknown_op", "unknown operation %r" % op)


def _control_reply(request: dict[str, Any], error: str | None,
                   error_text: str | None, **payload: Any) -> bytes:
    reply: dict[str, Any] = {"v": CONTROL_VERSION,
                             "rid": request.get("rid", "")}
    if error:
        reply["ok"] = False
        reply["error"] = error
        reply["message"] = error_text or error
    else:
        reply["ok"] = True
        reply.update(payload)
    return json.dumps(reply, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------------
# agent-side client (used by tools/world and the service tests)
# ---------------------------------------------------------------------------


class GnClient:
    """A small retrying control client.  Every call is one UDP datagram."""

    def __init__(self, host: str, port: int, *, timeout: float = 1.0,
                 attempts: int = 5, sock: Optional[socket.socket] = None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.attempts = attempts
        self._sock = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.settimeout(timeout)
        self._owned = sock is None
        self._rid = 0

    def close(self) -> None:
        if self._owned:
            try:
                self._sock.close()
            except OSError:
                pass

    def request(self, op: str, **fields: Any) -> dict[str, Any]:
        self._rid += 1
        rid = "%d-%s" % (self._rid, secrets.token_hex(3))
        payload = {"v": CONTROL_VERSION, "op": op, "rid": rid}
        payload.update(fields)
        wire = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(wire) > MAX_CONTROL_DATAGRAM:
            raise GnError("too_large", "control request exceeds the datagram")
        last: Optional[Exception] = None
        for _ in range(max(1, self.attempts)):
            self._sock.sendto(wire, (self.host, self.port))
            deadline = time.monotonic() + self.timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._sock.settimeout(max(0.01, remaining))
                try:
                    data, _addr = self._sock.recvfrom(MAX_CONTROL_DATAGRAM)
                except socket.timeout:
                    break
                except OSError as exc:
                    last = exc
                    break
                try:
                    reply = json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(reply, dict) or reply.get("rid") != rid:
                    continue
                if not reply.get("ok"):
                    raise GnError(str(reply.get("error", "error")),
                                  str(reply.get("message", "")))
                reply.pop("rid", None)
                reply.pop("v", None)
                reply.pop("ok", None)
                return reply
        raise GnError("timeout", "no control reply from %s:%d"
                      % (self.host, self.port))


def peer_identity(seed: str) -> tuple[str, str]:
    """Deterministic peer id + secret for a harness participant.

    Not a security boundary: the secret authenticates one agent to one room
    authority.  A real deployment issues it at account creation.
    """
    digest = hashlib.sha256(("peer:" + seed).encode("utf-8")).digest()
    return digest[:8].hex(), digest[8:24].hex()
