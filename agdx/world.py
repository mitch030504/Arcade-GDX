"""Independent online world matching for Arcade GDX (E1/E2).

This is the smallest real online plane for the fork:

* ``WorldService`` runs the independent GN room authority (UDP 20200) and
  L2 relay (UDP 20201) as daemon threads inside the launcher (or connects to an
  external authority).  The protocol implementation is vendored in
  ``agdx/world_gn.py`` from the main project's ``services/mkdx_auth/gn.py``.
* ``SeatAgent`` queues this cabinet for a 2/4 player room, learns the room's
  LAN group, slot (0..3) and virtual address (192.168.112.11..14), and keeps
  the room alive with heartbeats while the game runs.
* ``prepare_seat_paths`` writes the seat's group/slot into the fork's
  ``testmode_*.bin`` records and ``NetConfig.csv``, and its IP into
  ``mkdxhook.ini`` (plus ``MKDX_NETWORK_IP`` env) before launch.
* ``start_seat_process`` gives the guest a private rootless network namespace
  (``unshare -Urn``) with one TAP interface named ``eth0``.  The TAP fd is
  passed back to the launcher, whose ``RelayBridge`` wraps every Ethernet frame
  in the ``MKXR`` tunnel to ``GnRelay``.  The guest's discovery broadcast
  (20199) and unicast session frames (20100) are unchanged on the wire.

Not Namco All.Net, not AMAuthd and not TeknoParrot's service; there is no
interoperability claim.  The guest binary is never patched: its own matching
scene still performs the match, and the service only makes the room's members
visible to each other on one L2 segment.

Linux requirements for the seat helper: util-linux ``unshare`` with
unprivileged user namespaces enabled and ``/dev/net/tun`` present.  If a host
disables user namespaces, run the launcher as root (the helper then uses
``unshare -n``) or pre-create the network namespace and launch the whole
launcher inside it.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import identity as _identity, paths

from .world_gn import (
    GnClient,
    GnError,
    GnService,
    TUNNEL_ERR_FULL,
    TUNNEL_ERR_KEY,
    TUNNEL_ERR_ROOM,
    TUNNEL_OK,
    TUNNEL_TYPE_ACK,
    TUNNEL_TYPE_DATA,
    TUNNEL_TYPE_PONG,
    TunnelCodec,
    peer_identity,
)

TUNSETIFF = 0x400454CA
IFF_TAP = 0x0002
IFF_NO_PI = 0x1000
ETH_FRAME_MAX = 2048
POLL_SECONDS = 0.05
GN_SUBNET = "192.168.112."
GN_BROADCAST = GN_SUBNET + "255"
GN_GATEWAY = GN_SUBNET + "254"


class WorldError(RuntimeError):
    """A configuration, authority, relay or seat-helper failure."""


@dataclass
class WorldConfig:
    enabled: bool = False
    service: str = "auto"          # auto | 1 (embedded) | 0 (external)
    host: str = "127.0.0.1"        # authority/relay address this seat connects to
    bind: str = "127.0.0.1"        # embedded listener address
    relay_host: str = ""           # advertised relay host (default: host)
    control_port: int = 20200
    relay_port: int = 20201
    mode: str = "world"
    cc: int = 150
    course: str = "random"
    capacity: int = 4
    region: str = ""
    nearby: bool = True
    peer_seed: str = ""
    display_name: str = ""
    queue_timeout: float = 120.0
    heartbeat_seconds: float = 2.0
    netns: bool = True
    tap_name: str = "eth0"


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------

def _cfg_bool(value: str, default: bool = False) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return default


def _cfg_int(cp: configparser.ConfigParser, section: str, key: str,
             default: int) -> int:
    try:
        return cp.getint(section, key, fallback=default)
    except (ValueError, configparser.Error) as exc:
        raise WorldError(f"[{section}] {key} must be an integer: {exc}") from exc


def _cfg_float(cp: configparser.ConfigParser, section: str, key: str,
               default: float) -> float:
    try:
        return cp.getfloat(section, key, fallback=default)
    except (ValueError, configparser.Error) as exc:
        raise WorldError(f"[{section}] {key} must be a number: {exc}") from exc


def default_peer_seed(data_dir: str | None = None) -> str:
    """Stable per-installation seed; separate --data folders are separate seats."""
    data = os.path.abspath(os.path.expanduser(data_dir or paths.DATA))
    return f"{socket.gethostname()}|{data}"


def _default_display_name() -> str:
    return socket.gethostname() or "Player"


def read_config(ini_path: str | None = None) -> WorldConfig:
    """Read [Options] OnlineMatching and the [Network] World* options."""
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
    enabled = _cfg_bool(cp.get("Options", "OnlineMatching", fallback="0"), False)
    service_raw = str(cp.get("Network", "WorldService", fallback="auto")).strip().lower()
    if service_raw in ("", "auto"):
        service = "auto"
    elif service_raw in ("1", "true", "yes", "on", "embedded", "local"):
        service = "1"
    elif service_raw in ("0", "false", "no", "off", "external", "remote"):
        service = "0"
    else:
        raise WorldError(f"[Network] WorldService must be auto, 1 or 0 (got {service_raw!r})")

    capacity = _cfg_int(cp, "Network", "WorldCapacity", 4)
    if capacity not in (2, 4):
        raise WorldError("[Network] WorldCapacity must be 2 or 4")
    cc = _cfg_int(cp, "Network", "WorldCC", 150)
    if cc not in (50, 100, 150, 200):
        raise WorldError("[Network] WorldCC must be 50, 100, 150 or 200")
    control_port = _cfg_int(cp, "Network", "WorldControlPort", 20200)
    relay_port = _cfg_int(cp, "Network", "WorldRelayPort", 20201)
    for label, port in (("WorldControlPort", control_port), ("WorldRelayPort", relay_port)):
        if not 0 <= port <= 65535:
            raise WorldError(f"[Network] {label} must be 0..65535")
    heartbeat = _cfg_float(cp, "Network", "WorldHeartbeatSeconds", 2.0)
    if heartbeat < 0.2:
        raise WorldError("[Network] WorldHeartbeatSeconds must be >= 0.2")
    timeout = _cfg_float(cp, "Network", "WorldQueueTimeout", 120.0)
    if timeout <= 0:
        raise WorldError("[Network] WorldQueueTimeout must be > 0")
    mode = str(cp.get("Network", "WorldMode", fallback="world")).strip().lower() or "world"
    if mode not in ("world", "lan", "internet"):
        raise WorldError("[Network] WorldMode must be world, lan or internet")
    host = str(cp.get("Network", "WorldHost", fallback="127.0.0.1")).strip() or "127.0.0.1"
    bind = str(cp.get("Network", "WorldBind", fallback="127.0.0.1")).strip() or "127.0.0.1"
    relay_host = str(cp.get("Network", "WorldRelayHost", fallback="")).strip()
    region = str(cp.get("Network", "WorldRegion", fallback="")).strip()
    peer_seed = str(cp.get("Network", "WorldPeerSeed", fallback="")).strip()
    display_name = str(cp.get("Network", "WorldName", fallback="")).strip()
    if not display_name:
        # OnlineName of the active card (explicit identity name, else the
        # in-game player name on that card); empty when no such card exists.
        display_name = _identity.online_name_for_access(
            str(cp.get("Card", "AccessCode", fallback="")).strip())
    if not display_name:
        display_name = str(cp.get("Card", "Name", fallback="")).strip()
    if not display_name:
        display_name = _default_display_name()
    return WorldConfig(
        enabled=enabled,
        service=service,
        host=host,
        bind=bind,
        relay_host=relay_host,
        control_port=control_port,
        relay_port=relay_port,
        mode=mode,
        cc=cc,
        course=str(cp.get("Network", "WorldCourse", fallback="random")).strip() or "random",
        capacity=capacity,
        region=region,
        nearby=_cfg_bool(cp.get("Network", "WorldNearby", fallback="1"), True),
        peer_seed=peer_seed,
        display_name=display_name,
        queue_timeout=timeout,
        heartbeat_seconds=heartbeat,
        netns=_cfg_bool(cp.get("Network", "WorldNetns", fallback="1"), True),
        tap_name=str(cp.get("Network", "WorldTapName", fallback="eth0")).strip() or "eth0",
    )


# ---------------------------------------------------------------------------
# authority/relay service
# ---------------------------------------------------------------------------

def _probe_status(host: str, port: int, timeout: float = 0.8,
                  attempts: int = 1) -> Optional[dict[str, Any]]:
    client = GnClient(host, port, timeout=timeout, attempts=attempts)
    try:
        return client.request("status")
    except (GnError, OSError):
        return None
    finally:
        client.close()


def _service_lock_path(control_port: int, relay_port: int) -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(base, f"arcadegdx-world-{os.getuid()}-"
                              f"{control_port}-{relay_port}.lock")


def _acquire_service_lock(control_port: int, relay_port: int) -> Optional[int]:
    """Non-blocking host lock so four simultaneous seats do not both bind.

    GnRelay/GnService set SO_REUSEADDR on UDP sockets, so two processes could
    otherwise both bind the same port and silently split the relay traffic.
    """
    try:
        import fcntl
    except ImportError:
        return None
    path = _service_lock_path(control_port, relay_port)
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode("ascii"))
    return fd


class WorldService:
    """Lifecycle of the embedded GnService (control 20200 + relay 20201)."""

    def __init__(self, config: WorldConfig):
        self.config = config
        self._gn: Optional[GnService] = None
        self._lock_fd: Optional[int] = None
        self.endpoint: dict[str, Any] = {}
        self.owned = False
        self.reused = False

    def _release_lock(self) -> None:
        fd = self._lock_fd
        self._lock_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def _probe_until(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            reply = _probe_status(self.config.host, self.config.control_port,
                                  timeout=0.5, attempts=1)
            if reply is not None:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.15)

    def _reuse(self) -> dict[str, Any]:
        self.endpoint = {
            "host": self.config.host,
            "control_port": self.config.control_port,
            "relay_port": self.config.relay_port,
            "owned": False,
            "reused": True,
        }
        self.owned = False
        self.reused = True
        return self.endpoint

    def start(self) -> dict[str, Any]:
        cfg = self.config
        if cfg.service == "0":
            if not self._probe_until(1.5):
                raise WorldError(
                    f"no world authority answered at {cfg.host}:{cfg.control_port} "
                    "(set [Network] WorldService=auto/1 to start the embedded one)")
            return self._reuse()

        lock_fd = None
        if cfg.control_port and cfg.relay_port:
            lock_fd = _acquire_service_lock(cfg.control_port, cfg.relay_port)
            if lock_fd is None:
                # Another seat already owns the embedded service (or a stale
                # bind holds the port): reuse it when allowed.
                if self._probe_until(2.5):
                    return self._reuse()
                if cfg.service == "1":
                    raise WorldError(
                        f"world authority/relay on ports {cfg.control_port}/"
                        f"{cfg.relay_port} is already held by another process")
                raise WorldError(
                    f"could not claim ports {cfg.control_port}/{cfg.relay_port} "
                    "for the embedded world authority and no existing service "
                    "answered; stop the other process or set WorldService=0")

        advertised = cfg.relay_host or cfg.host
        gn: Optional[GnService] = None
        try:
            gn = GnService(bind=cfg.bind, control_port=cfg.control_port,
                           relay_port=cfg.relay_port, relay_host=advertised)
            ep = gn.start()
        except OSError as exc:
            if gn is not None:
                try:
                    gn.stop()
                except Exception:
                    pass
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass
            if cfg.service == "1":
                raise WorldError(
                    f"could not bind world authority/relay on {cfg.bind}:"
                    f"{cfg.control_port}/{cfg.relay_port}: {exc}") from exc
            if self._probe_until(2.0):
                return self._reuse()
            raise WorldError(
                f"could not bind world authority/relay on {cfg.bind}:"
                f"{cfg.control_port}/{cfg.relay_port}: {exc} "
                "(another service is using the port, or set WorldService=0 "
                "to connect to an external authority)") from exc

        self._lock_fd = lock_fd
        self._gn = gn
        self.owned = True
        self.reused = False
        self.endpoint = {
            "host": cfg.host,
            "bind": ep.get("host"),
            "control_port": ep.get("control_port"),
            "relay_port": ep.get("relay_port"),
            "owned": True,
        }
        return self.endpoint

    def status(self) -> dict[str, Any]:
        if self._gn is not None:
            auth = self._gn.authority.snapshot()
            relay = self._gn.relay.snapshot() if self._gn.relay is not None else None
            return {"ok": True, "owned": True, "endpoint": self.endpoint,
                    "service": auth, "relay": relay}
        reply = _probe_status(self.config.host, self.config.control_port,
                              timeout=1.0, attempts=2)
        if reply is None:
            raise WorldError(
                f"no world authority answered at {self.config.host}:"
                f"{self.config.control_port}")
        reply["owned"] = False
        return reply

    def stop(self) -> None:
        gn = self._gn
        self._gn = None
        if gn is not None:
            try:
                gn.stop()
            except Exception:
                pass
        self._release_lock()
        self.owned = False


# ---------------------------------------------------------------------------
# seat agent (rendezvous side)
# ---------------------------------------------------------------------------

class SeatAgent:
    """Client of the room authority for one cabinet seat."""

    def __init__(self, config: WorldConfig, clock=time.monotonic):
        self.config = config
        self.clock = clock
        self.client = GnClient(config.host, config.control_port, timeout=1.5,
                               attempts=4)
        self.peer_id = ""
        self.secret = ""
        self.room: dict[str, Any] = {}
        self.you: dict[str, Any] = {}
        self.slot = config.capacity  # replaced on join
        self.group = -1
        self.room_id = ""

    def register(self) -> dict[str, Any]:
        seed = self.config.peer_seed or default_peer_seed()
        self.peer_id, self.secret = peer_identity(seed)
        reply = self.client.request(
            "register", peer_id=self.peer_id, secret=self.secret,
            display_name=self.config.display_name or _default_display_name())
        return reply

    def queue(self) -> dict[str, Any]:
        if not self.peer_id:
            self.register()
        reply = self.client.request(
            "queue", peer_id=self.peer_id, secret=self.secret,
            mode=self.config.mode, cc=self.config.cc,
            course=self.config.course, capacity=self.config.capacity,
            region=self.config.region, cabinet_serial="",
            display_name=self.config.display_name or _default_display_name(),
            nearby=self.config.nearby, voice_port=0)
        if reply.get("room") and reply.get("you"):
            self.room = reply["room"]
            self.you = reply["you"]
            self._apply_identity()
        return reply

    def _apply_identity(self) -> None:
        you = self.you
        if not you:
            return
        self.slot = int(you["slot"])
        self.group = int(you["group"])
        self.room_id = str(you["room_id"])

    def _member_empty(self) -> bool:
        """True when the authority snapshot says this peer is disconnected."""
        if not self.room_id:
            return False
        for member in self.room.get("members", []):
            if member.get("peer_id") == self.peer_id:
                return bool(member.get("disconnected"))
        return False

    def rejoin(self) -> dict[str, Any]:
        reply = self.client.request(
            "rejoin", peer_id=self.peer_id, secret=self.secret,
            room_id=self.room_id, slot=self.slot, voice_port=0)
        if reply.get("room"):
            self.room = reply["room"]
        if reply.get("you"):
            self.you = reply["you"]
            self._apply_identity()
        return reply

    def _ensure_connected(self) -> None:
        if self._member_empty():
            self.rejoin()

    def join(self) -> dict[str, Any]:
        """Queue and wait until the room has its full 2/4-player set."""
        if not self.peer_id:
            self.register()
        deadline = self.clock() + max(0.5, float(self.config.queue_timeout))
        reply = self.queue()
        if self.you.get("room_id"):
            self._ensure_connected()
            return self.you
        while self.clock() < deadline:
            try:
                reply = self.client.request(
                    "heartbeat", peer_id=self.peer_id, secret=self.secret)
            except GnError as exc:
                if exc.code == "disconnected" and self.room_id:
                    self.rejoin()
                    return self.you
                raise
            if reply.get("room"):
                self.room = reply["room"]
            if reply.get("you") and reply["you"].get("room_id"):
                self.you = reply["you"]
                self._apply_identity()
                self._ensure_connected()
                return self.you
            time.sleep(0.2)
        raise WorldError(
            f"no {self.config.capacity}-player room formed within "
            f"{self.config.queue_timeout:g}s; start another Arcade GDX seat "
            "with the same World settings")

    def heartbeat(self, sel: int = -1, sub: int = -1) -> dict[str, Any]:
        try:
            reply = self.client.request(
                "heartbeat", peer_id=self.peer_id, secret=self.secret,
                room_id=self.room_id, sel=sel, sub=sub)
        except GnError as exc:
            if exc.code == "disconnected" and self.room_id:
                self.rejoin()
                return {"ok": True, "rejoined": True, "room": self.room,
                        "you": self.you}
            raise
        if reply.get("room"):
            self.room = reply["room"]
        if reply.get("you"):
            self.you = reply["you"]
            if self.you.get("room_id"):
                self._apply_identity()
        return reply

    def leave(self) -> None:
        if not self.peer_id:
            return
        try:
            self.client.request("leave", peer_id=self.peer_id,
                                secret=self.secret)
        except (GnError, OSError):
            pass

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# guest tree preparation (seat identity)
# ---------------------------------------------------------------------------

def seat_ip(slot: int) -> str:
    if not 0 <= int(slot) < 4:
        raise WorldError(f"slot out of range: {slot}")
    return f"{GN_SUBNET}{11 + int(slot)}"


def seat_mac(slot: int) -> str:
    if not 0 <= int(slot) < 4:
        raise WorldError(f"slot out of range: {slot}")
    return f"02:4b:44:58:00:{int(slot):02x}"


def _atomic_write(path: str, data: bytes) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    tmp = os.path.join(directory, f".{os.path.basename(path)}.tmp-{os.getpid()}")
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o644
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def patch_netconfig(path: str, group: int, slot: int) -> None:
    """Write NET_GROUP/NET_PCB_ID and LAN flags into the guest's NetConfig.csv."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise WorldError(
            f"NetConfig.csv not found at {path}; build the game first")
    data = Path(path).read_bytes()
    values = {
        "NET_GROUP": str(int(group)),
        "NET_PCB_ID": str(int(slot) + 1),
        "NET_USE_LAN": "TRUE",
        "NET_USE_INTERNET": "FALSE",
        "NET_USE_SHAREK": "FALSE",
    }
    for key, value in values.items():
        pattern = re.compile(
            rb"(?m)^(" + re.escape(key.encode()) + rb",)([^,\r\n]*)(,?)")

        def repl(match: re.Match[bytes], value=value) -> bytes:
            return match.group(1) + value.encode() + match.group(3)

        data, count = pattern.subn(repl, data, count=1)
        if count != 1:
            raise WorldError(f"{path}: could not patch {key}")
    _atomic_write(path, data)


def set_ini_option(path: str, section: str, key: str, value: str) -> None:
    """Minimal line-preserving INI option update (keeps user comments)."""
    path = os.path.abspath(path)
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        text = Path(path).read_text(encoding="latin-1")
    lines = text.splitlines(keepends=True)
    header = f"[{section}]"
    start = None
    for i, line in enumerate(lines):
        if line.strip().lower() == header.lower():
            start = i
            break
    if start is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append("\n" + header + "\n")
        lines.append(f"{key} = {value}\n")
        _atomic_write(path, "".join(lines).encode("utf-8"))
        return
    end = len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            end = i
            break
    key_re = re.compile(r"^(\s*" + re.escape(key) + r"\s*=\s*)(.*?)(\r?\n?)$",
                        re.IGNORECASE)
    for i in range(start + 1, end):
        match = key_re.match(lines[i])
        if match:
            lines[i] = f"{match.group(1)}{value}{match.group(3)}"
            _atomic_write(path, "".join(lines).encode("utf-8"))
            return
    insert = f"{key} = {value}\n"
    if end > 0 and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    lines.insert(end, insert)
    _atomic_write(path, "".join(lines).encode("utf-8"))


def patch_testmode_records(saves_dirs: list[str], group: int,
                           slot: int) -> dict[str, Any]:
    """Patch LAN group/cabinet ID into every valid testmode record.

    The fork stores Test Mode records under saves/F/TestMode and
    saves/G/TestMode.  If a directory has none yet (fresh installation), a
    factory record is created with the seat identity so slots > 0 work before
    the operator ever opens Test Mode.
    """
    from . import testmode as tm

    patched: list[str] = []
    created: list[str] = []
    for directory in saves_dirs:
        directory = os.path.abspath(directory)
        os.makedirs(directory, exist_ok=True)
        valid = [row for row in tm.candidates(directory)
                 if row.size == tm.SIZE and row.crc_ok]
        if valid:
            for row in valid:
                record = tm.Record.from_file(row.path)
                record.set("lan_group", int(group))
                record.set("cabinet_id", int(slot))
                tm.safe_write(record, row.path)
                patched.append(row.path)
            continue
        record = tm.Record.factory()
        record.set("lan_group", int(group))
        record.set("cabinet_id", int(slot))
        used = {row.suffix for row in tm.candidates(directory)}
        suffix = int(time.time())
        while suffix in used:
            suffix += 1
        target = os.path.join(directory, f"testmode_{suffix}.bin")
        tm.safe_write(record, target)
        created.append(target)
    return {"patched": patched, "created": created}


def prepare_seat_paths(group: int, slot: int, *, game_dir: str | None = None,
                       saves_f: str | None = None, saves_g: str | None = None,
                       ini_path: str | None = None) -> dict[str, Any]:
    """Apply the seat's group/slot/IP to the fork's guest data before launch."""
    game = game_dir or paths.GAME
    f_dir = saves_f or paths.SAVES_F
    g_dir = saves_g or paths.SAVES_G
    ini = ini_path or paths.INI
    ip = seat_ip(slot)
    netconfig = os.path.join(game, "Data", "System", "Config", "NetConfig.csv")
    patch_netconfig(netconfig, group, slot)
    records = patch_testmode_records(
        [os.path.join(f_dir, "TestMode"), os.path.join(g_dir, "TestMode")],
        group, slot)
    if os.path.isfile(ini):
        set_ini_option(ini, "Network", "IP", ip)
        set_ini_option(ini, "Network", "Gateway", GN_GATEWAY)
    return {
        "slot": int(slot),
        "group": int(group),
        "ip": ip,
        "netconfig": netconfig,
        "testmode": records,
        "ini": ini if os.path.isfile(ini) else None,
        "env": {"MKDX_NETWORK_IP": ip, "MKDX_NETWORK_GATEWAY": GN_GATEWAY},
    }


# ---------------------------------------------------------------------------
# parent-side relay bridge for the seat TAP
# ---------------------------------------------------------------------------

def classify_frame(frame: bytes) -> tuple[str, int]:
    """Classify one guest Ethernet frame without changing it (evidence only)."""
    if len(frame) < 14 + 20 + 8 or frame[12:14] != b"\x08\x00":
        return "other", 0
    ihl = (frame[14] & 0x0F) * 4
    if len(frame) < 14 + ihl + 8 or frame[23] != 17:
        return "other", 0
    payload = frame[14 + ihl + 8:]
    if len(payload) == 8 and payload[:5] == b"MK3\x12\x10":
        return "discovery", payload[7]
    if len(payload) >= 3:
        return "session", payload[0]
    return "other", 0


class RelayBridge:
    """Copy complete Ethernet frames between the seat TAP and the GN relay."""

    def __init__(self, relay_host: str, relay_port: int, room_id: int,
                 key: bytes, tap_fd: int, tap_name: str = "",
                 clock=time.monotonic):
        self.relay_addr = (relay_host, int(relay_port))
        self.room_id = int(room_id)
        self.key = bytes(key)
        self.clock = clock
        self.tap_fd = tap_fd
        self.tap_name = tap_name
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("0.0.0.0", 0))
        self._sock.setblocking(False)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.slot = -1
        self.tag = 0
        self.frames_in = 0
        self.frames_out = 0
        self.bytes_in = 0
        self.bytes_out = 0
        self.discovery_in = 0
        self.discovery_out = 0
        self.session_in: dict[int, int] = {}
        self.session_out: dict[int, int] = {}
        self.peer_slots: set[int] = set()
        self.rtt_samples: list[float] = []
        self.last_error = ""
        self.closed = False

    def hello(self, timeout: float = 7.0) -> None:
        wire = TunnelCodec.hello(self.room_id, self.key)
        deadline = time.monotonic() + timeout
        last_error = "no reply"
        while time.monotonic() < deadline:
            self._sock.sendto(wire, self.relay_addr)
            readable, _, _ = select.select([self._sock], [], [], 0.2)
            if not readable:
                continue
            data, _addr = self._sock.recvfrom(4096)
            try:
                ttype, room_id, status, payload = TunnelCodec.decode(data)
            except ValueError:
                continue
            if ttype != TUNNEL_TYPE_ACK or room_id != self.room_id:
                continue
            if status != TUNNEL_OK:
                names = {TUNNEL_ERR_ROOM: "unknown-room",
                         TUNNEL_ERR_KEY: "bad-key",
                         TUNNEL_ERR_FULL: "room-full"}
                last_error = "relay refused the room: " + names.get(status, str(status))
                if status == TUNNEL_ERR_FULL:
                    # The relay reclaims a crashed seat's silent slot after
                    # TUNNEL_STALE_SECONDS (5 s); retry instead of failing a
                    # quick relaunch.
                    time.sleep(0.2)
                    continue
                raise WorldError(last_error)
            if len(payload) < 5:
                continue
            self.slot = payload[0]
            self.tag = int.from_bytes(payload[1:5], "big")
            return
        raise WorldError(
            f"relay at {self.relay_addr[0]}:{self.relay_addr[1]} did not "
            f"accept the room hello ({last_error})")

    def ping(self, timeout: float = 1.0) -> Optional[float]:
        nonce = os.urandom(8)
        stamp = time.monotonic_ns()
        self._sock.sendto(TunnelCodec.ping(self.room_id, nonce, stamp),
                          self.relay_addr)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            readable, _, _ = select.select([self._sock], [], [], 0.1)
            if not readable:
                continue
            data, _addr = self._sock.recvfrom(4096)
            try:
                ttype, room_id, _status, payload = TunnelCodec.decode(data)
            except ValueError:
                continue
            if ttype != TUNNEL_TYPE_PONG or room_id != self.room_id:
                continue
            if payload[:8] != nonce:
                continue
            echoed = int.from_bytes(payload[8:16], "big")
            rtt = (time.monotonic_ns() - echoed) / 1e6
            self.rtt_samples.append(round(rtt, 3))
            return rtt
        return None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="agdx-world-bridge",
                                        daemon=True)
        self._thread.start()

    def run(self) -> None:
        self._sock.setblocking(False)
        try:
            os.set_blocking(self.tap_fd, False)
        except OSError:
            pass
        while not self._stop.is_set():
            try:
                readable, _, _ = select.select(
                    [self.tap_fd, self._sock], [], [], POLL_SECONDS)
            except (OSError, ValueError):
                return
            for source in readable:
                if source == self.tap_fd:
                    self._drain_tap()
                else:
                    self._drain_relay()

    def _drain_tap(self) -> None:
        while True:
            try:
                frame = os.read(self.tap_fd, ETH_FRAME_MAX)
            except (BlockingIOError, OSError):
                return
            if not frame:
                return
            self.frames_in += 1
            self.bytes_in += len(frame)
            kind, detail = classify_frame(frame)
            if kind == "discovery":
                self.discovery_in += 1
            elif kind == "session":
                self.session_in[detail] = self.session_in.get(detail, 0) + 1
            try:
                self._sock.sendto(
                    TunnelCodec.data(self.room_id, self.frames_in, frame),
                    self.relay_addr)
            except OSError as exc:
                self.last_error = str(exc)
                return

    def _drain_relay(self) -> None:
        while True:
            try:
                data, _addr = self._sock.recvfrom(65535)
            except (BlockingIOError, OSError):
                return
            try:
                ttype, _room, _seq, payload = TunnelCodec.decode(data)
            except ValueError:
                continue
            if ttype == TUNNEL_TYPE_PONG:
                continue
            if ttype != TUNNEL_TYPE_DATA or not payload:
                continue
            self.frames_out += 1
            self.bytes_out += len(payload)
            kind, detail = classify_frame(payload)
            if kind == "discovery":
                self.discovery_out += 1
                self.peer_slots.add(int(detail))
            elif kind == "session":
                self.session_out[detail] = self.session_out.get(detail, 0) + 1
            try:
                os.write(self.tap_fd, payload)
            except OSError as exc:
                self.last_error = str(exc)

    def stop(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.setblocking(True)
                sock.sendto(TunnelCodec.bye(self.room_id), self.relay_addr)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self.tap_fd >= 0:
            try:
                os.close(self.tap_fd)
            except OSError:
                pass
            self.tap_fd = -1

    def snapshot(self) -> dict[str, Any]:
        samples = self.rtt_samples
        return {
            "tap": self.tap_name,
            "slot": self.slot,
            "room_id": "%08x" % self.room_id,
            "frames_in": self.frames_in,
            "frames_out": self.frames_out,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "discovery_in": self.discovery_in,
            "discovery_out": self.discovery_out,
            "session_in": {f"0x{t:02x}": n for t, n in sorted(self.session_in.items())},
            "session_out": {f"0x{t:02x}": n for t, n in sorted(self.session_out.items())},
            "peer_slots": sorted(self.peer_slots),
            "rtt_ms": {
                "samples": len(samples),
                "min": min(samples) if samples else None,
                "max": max(samples) if samples else None,
                "mean": round(sum(samples) / len(samples), 3) if samples else None,
            },
            "last_error": self.last_error,
        }


# ---------------------------------------------------------------------------
# rootless seat namespace helper
# ---------------------------------------------------------------------------

class SeatProcess:
    """Helper child (running the guest in its netns) plus the TAP handshake."""

    def __init__(self, proc: subprocess.Popen, comm: Optional[socket.socket],
                 tap_fd: int, tap_name: str):
        self.proc = proc
        self._comm = comm
        self.tap_fd = tap_fd
        self.tap_name = tap_name
        self._released = False

    def go(self) -> None:
        if self._comm is not None and not self._released:
            try:
                self._comm.sendall(b"G")
            except OSError as exc:
                raise WorldError(f"could not release the guest helper: {exc}") from exc
            finally:
                try:
                    self._comm.close()
                except OSError:
                    pass
                self._comm = None
            self._released = True

    def wait(self, timeout: Optional[float] = None) -> int:
        rc = self.proc.wait(timeout=timeout)
        return 128 + (-rc) if rc < 0 else rc

    def poll(self) -> Optional[int]:
        return self.proc.poll()

    def terminate(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass

    def kill(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass

    def close(self) -> None:
        if self._comm is not None:
            try:
                self._comm.close()
            except OSError:
                pass
            self._comm = None

    def close_tap(self) -> None:
        if self.tap_fd >= 0:
            try:
                os.close(self.tap_fd)
            except OSError:
                pass
            self.tap_fd = -1


def _create_tap(name: str) -> int:
    import fcntl
    fd = os.open("/dev/net/tun", os.O_RDWR)
    try:
        ifr = struct.pack("16sH", name.encode()[:15], IFF_TAP | IFF_NO_PI)
        fcntl.ioctl(fd, TUNSETIFF, ifr)
        os.set_blocking(fd, False)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _run_ip(*args: str) -> None:
    result = subprocess.run(["ip", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise WorldError(f"ip {' '.join(args)} failed: "
                         f"{(result.stderr or result.stdout).strip()}")


def seat_child_main(argv: Optional[list[str]] = None) -> int:
    """Internal helper command: runs inside ``unshare -Urn``.

    Creates the TAP interface, configures the seat IP, hands the TAP fd to the
    parent over the passed Unix socket, waits for the release byte, and then
    runs the guest command in this namespace.
    """
    ap = argparse.ArgumentParser(prog="agdx _world_seat")
    ap.add_argument("--slot", type=int, required=True)
    ap.add_argument("--fd", type=int, required=True)
    ap.add_argument("--tap-name", default="eth0")
    ap.add_argument("guest", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    guest = list(args.guest)
    if guest and guest[0] == "--":
        guest = guest[1:]
    if not guest:
        print("world seat helper: no guest command given", file=sys.stderr)
        return 2
    comm = socket.socket(fileno=args.fd)
    tap_fd = -1
    try:
        slot = int(args.slot)
        ip = seat_ip(slot)
        tap_name = args.tap_name or "eth0"
        tap_fd = _create_tap(tap_name)
        _run_ip("link", "set", "lo", "up")
        _run_ip("link", "set", tap_name, "address", seat_mac(slot))
        _run_ip("addr", "add", f"{ip}/24", "broadcast", GN_BROADCAST,
                "dev", tap_name)
        _run_ip("link", "set", tap_name, "up")
        # The guest's limited broadcast needs a default route or the kernel
        # answers ENETUNREACH (measured in the main project's netns lane).
        _run_ip("route", "add", "default", "via", GN_GATEWAY)
        comm.sendmsg([b"OK"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                struct.pack("i", tap_fd))])
        os.close(tap_fd)
        tap_fd = -1
        release = comm.recv(1)
        comm.close()
        comm = None
        if release != b"G":
            print("world seat helper: parent did not release the guest",
                  file=sys.stderr)
            return 1
        child = subprocess.Popen(guest)
        rc = child.wait()
        # Bound to this netns only: do not leave a wineserver holding it open.
        ws = shutil.which("wineserver", path=os.environ.get("PATH"))
        if ws:
            try:
                subprocess.run([ws, "-k"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=5)
            except Exception:
                pass
        return 128 + (-rc) if rc < 0 else rc
    except Exception as exc:
        try:
            comm.sendmsg([("ERR:" + str(exc)).encode("utf-8", "replace")])
        except Exception:
            pass
        print(f"world seat helper: {exc}", file=sys.stderr)
        return 1
    finally:
        if tap_fd >= 0:
            try:
                os.close(tap_fd)
            except OSError:
                pass
        if comm is not None:
            try:
                comm.close()
            except OSError:
                pass


def start_seat_process(cmd: list[str], env: dict[str, str], cwd: str,
                       slot: int, tap_name: str = "eth0",
                       timeout: float = 10.0) -> SeatProcess:
    """Start the seat helper under a rootless user+net namespace."""
    if paths.WINDOWS:
        raise WorldError(
            "online matching seat helper needs Linux unshare/netns; "
            "Windows online seat networking is not implemented")
    unshare = shutil.which("unshare")
    if not unshare:
        raise WorldError(
            "online matching needs util-linux 'unshare' (iproute2) for the "
            "seat network namespace")
    parent_sock, child_sock = socket.socketpair(socket.AF_UNIX,
                                                socket.SOCK_STREAM)
    flags = "-n" if os.geteuid() == 0 else "-Urn"
    helper = [unshare, flags, "--"] + paths.self_cmd(
        "_world_seat", "--slot", str(int(slot)), "--fd", str(child_sock.fileno()),
        "--tap-name", tap_name, "--") + list(cmd)
    try:
        proc = subprocess.Popen(helper, env=env, cwd=cwd,
                                pass_fds=(child_sock.fileno(),))
    except OSError as exc:
        parent_sock.close()
        child_sock.close()
        raise WorldError(f"could not start seat helper: {exc}") from exc
    child_sock.close()
    parent_sock.settimeout(timeout)
    try:
        msg, ancdata, _flags, _addr = parent_sock.recvmsg(
            4096, socket.CMSG_SPACE(4))
    except (socket.timeout, OSError) as exc:
        try:
            proc.kill()
        except OSError:
            pass
        parent_sock.close()
        raise WorldError(
            "seat helper did not return a TAP fd "
            f"({exc}); check /dev/net/tun and unprivileged user namespaces "
            "(/proc/sys/kernel/unprivileged_userns_clone)") from exc
    if msg != b"OK" or not ancdata:
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
        parent_sock.close()
        detail = msg.decode("utf-8", "replace") if msg else "helper exited"
        raise WorldError(f"seat helper failed: {detail}")
    tap_fd = None
    for level, kind, data in ancdata:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS \
                and len(data) >= 4:
            tap_fd = struct.unpack("i", data[:4])[0]
            break
    if tap_fd is None:
        try:
            proc.kill()
        except OSError:
            pass
        parent_sock.close()
        raise WorldError("seat helper sent no TAP descriptor")
    return SeatProcess(proc, parent_sock, tap_fd, tap_name)


# ---------------------------------------------------------------------------
# combined online session (used by play.py)
# ---------------------------------------------------------------------------

class OnlineSession:
    """One seat's world-matching lifecycle for a game launch."""

    def __init__(self, config: WorldConfig, *, game_dir: str | None = None,
                 saves_f: str | None = None, saves_g: str | None = None,
                 ini_path: str | None = None):
        self.config = config
        self.service = WorldService(config)
        self.agent = SeatAgent(config)
        self.bridge: Optional[RelayBridge] = None
        self.seat_process: Optional[SeatProcess] = None
        self._stop = threading.Event()
        self._heartbeat_thread: Optional[threading.Thread] = None
        self.info: dict[str, Any] = {}
        self.prepare_info: dict[str, Any] = {}
        self.last_error = ""
        self._paths = {"game_dir": game_dir, "saves_f": saves_f,
                       "saves_g": saves_g, "ini_path": ini_path}

    def enter(self) -> dict[str, Any]:
        ep = self.service.start()
        try:
            self.agent.register()
            print(f"[online] waiting for a {self.config.capacity}-player room "
                  f"at {self.config.host}:{self.config.control_port} ...",
                  flush=True)
            you = self.agent.join()
            self.info = {
                "peer_id": self.agent.peer_id,
                "room_id": self.agent.room_id,
                "slot": self.agent.slot,
                "group": self.agent.group,
                "virtual_ip": you.get("virtual_ip"),
                "participants": you.get("participants", []),
                "relay": you.get("relay") or {},
                "endpoint": ep,
            }
            self.prepare_info = prepare_seat_paths(
                self.agent.group, self.agent.slot, **self._paths)
            print(f"[online] room {self.agent.room_id} group {self.agent.group} "
                  f"slot {self.agent.slot} ip {seat_ip(self.agent.slot)}",
                  flush=True)
            return self.info
        except BaseException:
            self.close()
            raise

    def _start_heartbeat(self) -> None:
        if self._heartbeat_thread is not None:
            return

        def loop() -> None:
            interval = max(0.2, float(self.config.heartbeat_seconds))
            while not self._stop.wait(interval):
                try:
                    self.agent.heartbeat()
                except GnError as exc:
                    self.last_error = f"{exc.code}: {exc.message}"
                    if exc.code in ("no_room", "not_a_member", "disconnected",
                                    "unknown_peer", "timeout"):
                        break
                except Exception as exc:  # noqa: BLE001 - keep game alive
                    self.last_error = str(exc)

        self._heartbeat_thread = threading.Thread(
            target=loop, name="agdx-world-heartbeat", daemon=True)
        self._heartbeat_thread.start()

    def _relay_target(self) -> tuple[str, int, int, bytes]:
        relay = self.agent.you.get("relay") or self.info.get("relay") or {}
        if not relay:
            raise WorldError("the authority did not hand out relay credentials")
        configured = str(self.config.relay_host or "").strip()
        announced = str(relay.get("host") or "").strip()
        host = configured or announced or self.config.host
        local_names = ("", "127.0.0.1", "localhost", "::1", "::")
        if host in ("0.0.0.0", "::"):
            host = self.config.host
        if host in ("127.0.0.1", "::1", "localhost") and \
                self.config.host not in local_names:
            host = self.config.host
        return (host, int(relay["port"]), int(str(relay["room_id"]), 16),
                bytes.fromhex(str(relay["key"])))

    def spawn(self, cmd: list[str], env: dict[str, str], cwd: str) -> Any:
        """Launch the guest (TAP+relay bridge in netns mode) and heartbeats."""
        full_env = dict(env)
        full_env.update(self.prepare_info.get("env", {}))
        ip = seat_ip(self.agent.slot)
        full_env["MKDX_NETWORK_IP"] = ip
        full_env["MKDX_NETWORK_GATEWAY"] = GN_GATEWAY
        if not self.config.netns:
            self._start_heartbeat()
            return subprocess.Popen(cmd, cwd=cwd, env=full_env)
        seat = start_seat_process(cmd, full_env, cwd, self.agent.slot,
                                  tap_name=self.config.tap_name)
        # Transfer TAP ownership to the bridge so close() cannot double-close.
        tap_fd = seat.tap_fd
        seat.tap_fd = -1
        bridge: Optional[RelayBridge] = None
        try:
            host, port, room_id, key = self._relay_target()
            bridge = RelayBridge(host, port, room_id, key, tap_fd,
                                 seat.tap_name)
            self.bridge = bridge
            bridge.hello()
            bridge.ping(timeout=1.0)
            bridge.start()
            self.seat_process = seat
            seat.go()
            self._start_heartbeat()
            return seat
        except BaseException:
            if bridge is not None:
                try:
                    bridge.stop()
                except Exception:
                    pass
                self.bridge = None
            else:
                try:
                    os.close(tap_fd)
                except OSError:
                    pass
            try:
                seat.kill()
            except Exception:
                pass
            seat.close()
            self.close()
            raise

    def snapshot(self) -> dict[str, Any]:
        return {
            "info": self.info,
            "prepare": self.prepare_info,
            "bridge": self.bridge.snapshot() if self.bridge else None,
            "endpoint": self.service.endpoint,
            "last_error": self.last_error,
        }

    def close(self) -> None:
        self._stop.set()
        thread = self._heartbeat_thread
        self._heartbeat_thread = None
        if thread is not None:
            thread.join(timeout=2.0)
        bridge = self.bridge
        self.bridge = None
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:
                pass
        seat = self.seat_process
        self.seat_process = None
        if seat is not None:
            if seat.poll() is None:
                seat.terminate()
                try:
                    seat.wait(timeout=3.0)
                except Exception:
                    seat.kill()
            seat.close()
            seat.close_tap()
        try:
            self.agent.leave()
        except Exception:
            pass
        self.agent.close()
        self.service.stop()


# ---------------------------------------------------------------------------
# CLI: run.py online serve|status|doctor
# ---------------------------------------------------------------------------

def _doctor() -> dict[str, Any]:
    unshare = shutil.which("unshare")
    tun = os.path.exists("/dev/net/tun")
    info = {
        "platform": sys.platform,
        "unshare": unshare,
        "dev_net_tun": tun,
        "uid": os.geteuid() if hasattr(os, "geteuid") else None,
    }
    if unshare:
        flags = "-n" if info["uid"] == 0 else "-Urn"
        try:
            r = subprocess.run([unshare, flags, "--", "sh", "-c",
                                "ip link set lo up && test -e /dev/net/tun"],
                               capture_output=True, text=True, timeout=5)
            info["netns_ok"] = r.returncode == 0
            if r.returncode != 0:
                info["netns_error"] = (r.stderr or r.stdout).strip()
        except Exception as exc:
            info["netns_ok"] = False
            info["netns_error"] = str(exc)
    else:
        info["netns_ok"] = False
    return info


def _serve(args: argparse.Namespace) -> int:
    advertised = args.relay_host or (
        "127.0.0.1" if args.bind in ("127.0.0.1", "localhost", "::1")
        else args.bind)
    try:
        gn = GnService(bind=args.bind, control_port=args.control_port,
                       relay_port=args.relay_port, relay_host=advertised)
        endpoint = gn.start()
    except OSError as exc:
        print(f"could not start world service: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, "endpoint": endpoint}, separators=(",", ":")),
          flush=True)
    stop = threading.Event()

    def _sig(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    try:
        while not stop.wait(0.5):
            pass
    finally:
        gn.stop()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="agdx online",
        description="Independent GN world matchmaking authority/relay for Arcade GDX.")
    sub = ap.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve", help="run authority (20200) + relay (20201)")
    p_serve.add_argument("--bind", default="127.0.0.1")
    p_serve.add_argument("--relay-host", default="")
    p_serve.add_argument("--control-port", type=int, default=20200)
    p_serve.add_argument("--relay-port", type=int, default=20201)
    p_status = sub.add_parser("status", help="query an authority's status")
    p_status.add_argument("--host", default="")
    p_status.add_argument("--port", type=int, default=0)
    sub.add_parser("doctor", help="check the Linux seat network helper")
    args = ap.parse_args(argv)
    if args.command == "doctor":
        print(json.dumps(_doctor(), indent=2))
        return 0
    if args.command == "status":
        try:
            cfg = read_config()
            host = args.host or cfg.host
            port = args.port or cfg.control_port
        except WorldError:
            host = args.host or "127.0.0.1"
            port = args.port or 20200
        reply = _probe_status(host, port, timeout=1.0, attempts=2)
        if reply is None:
            print(json.dumps({"ok": False,
                              "error": f"no authority at {host}:{port}"},
                             separators=(",", ":")))
            return 1
        print(json.dumps(reply, indent=2))
        return 0
    if args.command == "serve":
        return _serve(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
