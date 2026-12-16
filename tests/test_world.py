#!/usr/bin/env python3
"""Host tests for the independent online world plane (agdx.world).

No game, Wine or GPU is needed.  The integration mesh at the end uses the
real rootless ``unshare -Urn`` TAP seat helper and is skipped when this host
has no unprivileged user namespaces or /dev/net/tun.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import camera  # noqa: E402
from agdx import testmode as tm  # noqa: E402
from agdx import world  # noqa: E402
from agdx.world_gn import (  # noqa: E402
    GnClient,
    GnError,
    GnRelay,
    RoomAuthority,
    TunnelCodec,
    peer_identity,
    TUNNEL_TYPE_ACK,
    TUNNEL_TYPE_DATA,
    TUNNEL_OK,
)

NETCONFIG = (
    b"// NetConfig.csv,,\r\n"
    b"[System],,,\r\n"
    b"NET_USE_LAN,FALSE,note,\r\n"
    b"NET_USE_INTERNET,FALSE,note,\r\n"
    b"NET_USE_SHAREK,FALSE,note,\r\n"
    b"NET_PCB_ID,0,note,\r\n"
    b"NET_GROUP,0,note,\r\n"
    b"NET_BP_ACCESS_CODE,,note,\r\n"
)

MESH_GUEST = r'''
import json, socket, subprocess, sys, time
slot = int(sys.argv[1]); group = int(sys.argv[2]); out = sys.argv[3]
own = subprocess.run(["ip", "-4", "-o", "addr", "show", "eth0"],
                     capture_output=True, text=True).stdout.split()[3].split("/")[0]
disc = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
disc.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
disc.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
disc.bind(("0.0.0.0", 20199))
sess = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sess.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sess.bind(("0.0.0.0", 20100))
wire = bytes([0x4D, 0x4B, 0x33, 0x12, 0x10, 0, group, slot])
peers = set(); deadline = time.time() + 3.0; last = 0
while time.time() < deadline:
    now = time.time()
    if now - last > 0.15:
        disc.sendto(wire, ("255.255.255.255", 20199)); last = now
    disc.settimeout(0.05)
    try:
        data, addr = disc.recvfrom(1024)
    except socket.timeout:
        continue
    if len(data) == 8 and data[:5] == b"MK3\x12\x10" and data[6] == group and addr[0] != own:
        peers.add(addr[0])
received = set(); deadline = time.time() + 3.0; last = 0
while time.time() < deadline and len(received) < len(peers):
    now = time.time()
    if now - last > 0.2:
        for ip in sorted(peers):
            sess.sendto(b"\x0f\x00\x1fHELLO" + bytes([slot]), (ip, 20100))
        last = now
    sess.settimeout(0.05)
    try:
        data, addr = sess.recvfrom(1024)
    except socket.timeout:
        continue
    if data.startswith(b"\x0f\x00\x1fHELLO") and addr[0] != own:
        received.add(addr[0])
open(out, "w").write(json.dumps({
    "slot": slot, "ip": own, "peers": sorted(peers),
    "received": sorted(received)}))
'''


def _wait_status(host, port, value=True, timeout=3.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        client = GnClient(host, port, timeout=0.4, attempts=1)
        try:
            last = client.request("status")
            if bool(last) is value:
                return last
        except Exception:
            pass
        finally:
            client.close()
        time.sleep(0.05)
    return last


class ConfigTests(unittest.TestCase):
    def test_fork_default_ini_has_online_off_and_fixed_ports(self):
        cfg = world.read_config(os.path.join(ROOT, "hook", "mkdxhook.ini"))
        self.assertFalse(cfg.enabled)
        self.assertEqual(cfg.control_port, 20200)
        self.assertEqual(cfg.relay_port, 20201)
        self.assertEqual(cfg.capacity, 4)
        self.assertEqual(cfg.service, "auto")
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertTrue(cfg.netns)
        self.assertEqual((cfg.probe_timeout, cfg.probe_attempts), (0.5, 1))

    def test_config_options_parse_and_invalid_values_fail(self):
        with tempfile.TemporaryDirectory() as d:
            ini = os.path.join(d, "mkdxhook.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write(
                    "[Options]\nOnlineMatching = 1\n[Network]\n"
                    "WorldService = 0\nWorldHost = 203.0.113.5\n"
                    "WorldControlPort = 21200\nWorldRelayPort = 21201\n"
                    "WorldCapacity = 2\nWorldCC = 100\nWorldMode = internet\n"
                    "WorldRegion = EU\nWorldNearby = 0\nWorldName = MARIO\n"
                    "WorldPeerSeed = seat-1\nWorldQueueTimeout = 5\n"
                    "WorldHeartbeatSeconds = 0.5\nWorldNetns = 0\n"
                    "WorldProbeTimeout = 1.0\nWorldProbeAttempts = 2\n"
                    "[Card]\nName = CARDNAME\n")
            cfg = world.read_config(ini)
            self.assertTrue(cfg.enabled)
            self.assertEqual(cfg.service, "0")
            self.assertEqual(cfg.host, "203.0.113.5")
            self.assertEqual((cfg.control_port, cfg.relay_port), (21200, 21201))
            self.assertEqual(cfg.capacity, 2)
            self.assertEqual(cfg.cc, 100)
            self.assertEqual(cfg.mode, "internet")
            self.assertEqual(cfg.region, "EU")
            self.assertFalse(cfg.nearby)
            self.assertEqual(cfg.display_name, "MARIO")
            self.assertEqual(cfg.peer_seed, "seat-1")
            self.assertEqual(cfg.queue_timeout, 5.0)
            self.assertEqual(cfg.heartbeat_seconds, 0.5)
            self.assertFalse(cfg.netns)
            self.assertEqual((cfg.probe_timeout, cfg.probe_attempts), (1.0, 2))

            with open(ini, "w", encoding="utf-8") as f:
                f.write("[Options]\nOnlineMatching = 1\n[Network]\nWorldCapacity = 3\n")
            with self.assertRaises(world.WorldError):
                world.read_config(ini)
            for bad in ("WorldProbeTimeout = 0\n",
                        "WorldProbeTimeout = -1\n",
                        "WorldProbeAttempts = 0\n",
                        "WorldProbeAttempts = 11\n"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[Options]\nOnlineMatching = 1\n[Network]\n" + bad)
                with self.assertRaises(world.WorldError):
                    world.read_config(ini)

    def test_seat_addresses_and_mac(self):
        self.assertEqual([world.seat_ip(i) for i in range(4)],
                         ["192.168.112.11", "192.168.112.12",
                          "192.168.112.13", "192.168.112.14"])
        self.assertEqual(world.seat_mac(0), "02:4b:44:58:00:00")
        self.assertEqual(world.seat_mac(3), "02:4b:44:58:00:03")
        with self.assertRaises(world.WorldError):
            world.seat_ip(4)


class SeatPreparationTests(unittest.TestCase):
    def _tree(self, d):
        game = os.path.join(d, "game")
        cfgdir = os.path.join(game, "Data", "System", "Config")
        os.makedirs(cfgdir)
        netconfig = os.path.join(cfgdir, "NetConfig.csv")
        with open(netconfig, "wb") as f:
            f.write(NETCONFIG)
        saves_f = os.path.join(d, "saves", "F")
        saves_g = os.path.join(d, "saves", "G")
        os.makedirs(os.path.join(saves_f, "TestMode"))
        ini = os.path.join(game, "mkdxhook.ini")
        with open(ini, "w", encoding="utf-8") as f:
            f.write("; keep this comment\n[Options]\nOnlineMatching = 0\n"
                    "[Network]\nIP = 192.168.112.11\nGateway = 192.168.112.254\n")
        return game, saves_f, saves_g, netconfig, ini

    def test_prepare_patches_netconfig_testmode_and_ini(self):
        with tempfile.TemporaryDirectory() as d:
            game, saves_f, saves_g, netconfig, ini = self._tree(d)
            record = tm.Record.factory()
            record.set("credits", 5)
            source = os.path.join(saves_f, "TestMode", "testmode_100.bin")
            tm.safe_write(record, source)

            info = world.prepare_seat_paths(
                7, 2, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                ini_path=ini)
            self.assertEqual(info["slot"], 2)
            self.assertEqual(info["group"], 7)
            self.assertEqual(info["ip"], "192.168.112.13")
            self.assertEqual(info["env"]["MKDX_NETWORK_IP"], "192.168.112.13")

            with open(netconfig, "rb") as fh:
                data = fh.read()
            self.assertIn(b"NET_GROUP,7,note,", data)
            self.assertIn(b"NET_PCB_ID,3,note,", data)
            self.assertIn(b"NET_USE_LAN,TRUE,note,", data)
            self.assertIn(b"NET_USE_INTERNET,FALSE,note,", data)
            self.assertIn(b"NET_USE_SHAREK,FALSE,note,", data)
            self.assertIn(b"NET_BP_ACCESS_CODE,,note,", data)

            f_rec = tm.Record.from_file(source)
            self.assertEqual(f_rec.get("lan_group"), 7)
            self.assertEqual(f_rec.get("cabinet_id"), 2)
            self.assertEqual(f_rec.get("credits"), 5)     # preserved
            self.assertEqual(len(info["testmode"]["patched"]), 1)
            self.assertEqual(len(info["testmode"]["created"]), 1)
            g_files = os.listdir(os.path.join(saves_g, "TestMode"))
            self.assertEqual(len(g_files), 1)
            g_rec = tm.Record.from_file(os.path.join(saves_g, "TestMode", g_files[0]))
            self.assertEqual((g_rec.get("lan_group"), g_rec.get("cabinet_id")), (7, 2))

            with open(ini, encoding="utf-8") as fh:
                ini_text = fh.read()
            self.assertIn("; keep this comment", ini_text)
            self.assertIn("IP = 192.168.112.13", ini_text)
            self.assertIn("OnlineMatching = 0", ini_text)

            # Idempotent second pass: no second record is created in G.
            info2 = world.prepare_seat_paths(
                7, 2, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                ini_path=ini)
            self.assertEqual(info2["testmode"]["created"], [])
            self.assertEqual(len(os.listdir(os.path.join(saves_g, "TestMode"))), 1)

    def test_missing_netconfig_is_a_world_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(world.WorldError):
                world.prepare_seat_paths(1, 0, game_dir=d,
                                         saves_f=os.path.join(d, "F"),
                                         saves_g=os.path.join(d, "G"),
                                         ini_path=os.path.join(d, "x.ini"))

    def test_set_ini_option_inserts_section_when_missing(self):
        with tempfile.TemporaryDirectory() as d:
            ini = os.path.join(d, "mkdxhook.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[Options]\nA = 1\n")
            world.set_ini_option(ini, "Network", "IP", "192.168.112.12")
            with open(ini, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("[Network]", text)
            self.assertIn("IP = 192.168.112.12", text)
            self.assertIn("A = 1", text)


class ServiceTests(unittest.TestCase):
    def test_embedded_service_threads_and_auto_reuse(self):
        cfg = world.WorldConfig(
            enabled=True, service="auto", host="127.0.0.1",
            bind="127.0.0.1", control_port=0, relay_port=0)
        svc = world.WorldService(cfg)
        ep = svc.start()
        self.assertTrue(ep["owned"])
        self.assertGreater(ep["control_port"], 0)
        self.assertGreater(ep["relay_port"], 0)
        try:
            st = svc.status()
            self.assertEqual(st["service"]["service"], "mkdx_gn")
            self.assertEqual(st["relay"]["port"], ep["relay_port"])
            reply = world._probe_status("127.0.0.1", ep["control_port"],
                                        timeout=1.0, attempts=2)
            self.assertIsNotNone(reply)
            self.assertIn("service", reply)
        finally:
            svc.stop()
        self.assertIsNone(world._probe_status("127.0.0.1", ep["control_port"],
                                              timeout=0.2, attempts=1))

    def test_external_probe_uses_configured_timeout_and_attempts(self):
        cfg = world.WorldConfig(
            enabled=True, service="0", host="127.0.0.1", control_port=1,
            relay_port=2, probe_timeout=0.25, probe_attempts=2)
        calls = []
        orig = world._probe_status

        def fake(host, port, timeout=0.8, attempts=1):
            calls.append((host, port, timeout, attempts))
            return None if len(calls) == 1 else {"service": "mkdx_gn"}

        world._probe_status = fake
        try:
            svc = world.WorldService(cfg)
            ep = svc.start()
        finally:
            world._probe_status = orig
        self.assertTrue(ep["reused"])
        self.assertEqual(calls[0], ("127.0.0.1", 1, 0.25, 2))
        self.assertGreaterEqual(len(calls), 2)

    def test_auto_reuses_existing_service_on_fixed_ports(self):
        # Pick free UDP ports first, then exercise the host file lock.
        probes = []
        for _ in range(2):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0))
            probes.append(s)
        control = probes[0].getsockname()[1]
        relay = probes[1].getsockname()[1]
        for s in probes:
            s.close()
        cfg = world.WorldConfig(
            enabled=True, service="auto", host="127.0.0.1",
            bind="127.0.0.1", control_port=control, relay_port=relay)
        first = world.WorldService(cfg)
        second = world.WorldService(cfg)
        try:
            ep1 = first.start()
            self.assertTrue(ep1["owned"])
            ep2 = second.start()
            self.assertFalse(ep2["owned"])
            self.assertTrue(ep2["reused"])
            # Stopping the reusing seat must not stop the owner.
            second.stop()
            self.assertIsNotNone(world._probe_status(
                "127.0.0.1", control, timeout=1.0, attempts=2))
        finally:
            second.stop()
            first.stop()


class SeatAgentTests(unittest.TestCase):
    def test_four_seats_room_and_relay_replication(self):
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        agents = []
        try:
            for i in range(4):
                cfg = world.WorldConfig(
                    enabled=True, service="0", host="127.0.0.1",
                    control_port=ep["control_port"],
                    relay_port=ep["relay_port"], peer_seed=f"seat-{i}",
                    capacity=4, display_name=f"P{i}", queue_timeout=5)
                agent = world.SeatAgent(cfg)
                agent.register()
                agents.append(agent)

            # Queue concurrently; the fourth completes the room.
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
            self.assertEqual({a.room_id for a in agents}, {agents[0].room_id})
            # The four queue requests raced: the authority seats peers in
            # arrival order, so creation order is not slot order.  The room
            # must still hold exactly seats 0..3 and each agent's own view
            # must agree with the seat table.
            self.assertEqual(sorted(a.slot for a in agents), [0, 1, 2, 3])
            agents.sort(key=lambda a: a.slot)
            self.assertEqual({a.group for a in agents}, {agents[0].group})
            self.assertEqual([a.you["virtual_ip"] for a in agents],
                             [world.seat_ip(i) for i in range(4)])
            for slot, agent in enumerate(agents):
                self.assertEqual(agent.you["slot"], slot)
            keys = {a.you["relay"]["key"] for a in agents}
            self.assertEqual(len(keys), 1)

            # Four raw tunnel members replicate discovery and session frames.
            room_id = int(agents[0].room_id, 16)
            key = bytes.fromhex(keys.pop())
            socks = []
            try:
                for _ in range(4):
                    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    s.bind(("127.0.0.1", 0))
                    s.settimeout(2.0)
                    s.sendto(TunnelCodec.hello(room_id, key),
                             ("127.0.0.1", ep["relay_port"]))
                    data, _ = s.recvfrom(4096)
                    ttype, got_room, status, _payload = TunnelCodec.decode(data)
                    self.assertEqual((ttype, got_room, status),
                                     (TUNNEL_TYPE_ACK, room_id, TUNNEL_OK))
                    socks.append(s)
                for i, s in enumerate(socks):
                    frame = b"\x0f\x00\x1f" + bytes([i]) * 28
                    s.sendto(TunnelCodec.data(room_id, i + 1, frame),
                             ("127.0.0.1", ep["relay_port"]))
                received = 0
                for s in socks:
                    for _ in range(3):
                        data, _ = s.recvfrom(4096)
                        ttype, got_room, _seq, payload = TunnelCodec.decode(data)
                        if ttype == TUNNEL_TYPE_DATA and got_room == room_id and payload:
                            received += 1
                self.assertEqual(received, 4 * 3)
            finally:
                for s in socks:
                    s.close()
            # Heartbeats keep the member alive and expose the room.
            reply = agents[0].heartbeat()
            self.assertEqual(reply["room"]["room_id"], agents[0].room_id)
            self.assertEqual(len(reply["room"]["members"]), 4)
        finally:
            for a in agents:
                a.leave()
                a.close()
            svc.stop()

    def test_slots_follow_queue_arrival_order_not_creation_order(self):
        """Slots are seats handed out in queue order; re-queue keeps them.

        Controlled arrivals (one queue call at a time, in an order that is
        not creation order) pin the policy without depending on thread
        scheduling: the first peer to queue is seat 0, and so on.
        """
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        agents = []
        try:
            for i in range(4):
                cfg = world.WorldConfig(
                    enabled=True, service="0", host="127.0.0.1",
                    control_port=ep["control_port"],
                    relay_port=ep["relay_port"], peer_seed=f"order-{i}",
                    capacity=4, display_name=f"O{i}", queue_timeout=5)
                agent = world.SeatAgent(cfg)
                agent.register()
                agents.append(agent)
            arrival = [agents[3], agents[1], agents[0], agents[2]]
            for agent in arrival:
                agent.queue()
            for agent in agents:
                deadline = time.monotonic() + 3
                while (time.monotonic() < deadline
                       and not agent.you.get("room_id")):
                    agent.heartbeat()
                    time.sleep(0.02)
            self.assertEqual([a.slot for a in arrival], [0, 1, 2, 3])
            self.assertEqual([a.slot for a in agents], [2, 1, 3, 0])
            self.assertEqual([a.you["virtual_ip"] for a in arrival],
                             [world.seat_ip(i) for i in range(4)])
            # Queueing and heartbeating again is idempotent: a seat never
            # moves once the room exists (rejoin also asks for its old slot).
            for agent in agents:
                agent.queue()
                agent.heartbeat()
            self.assertEqual([a.slot for a in arrival], [0, 1, 2, 3])
            self.assertEqual(len({a.you["virtual_ip"] for a in agents}), 4)
        finally:
            for a in agents:
                a.leave()
                a.close()
            svc.stop()


def _room_agents(ep, capacity, prefix):
    """Register + queue ``capacity`` SeatAgents; return them sorted by slot."""
    agents = []
    for i in range(capacity):
        cfg = world.WorldConfig(
            enabled=True, service="0", host="127.0.0.1",
            control_port=ep["control_port"], relay_port=ep["relay_port"],
            peer_seed=f"{prefix}-{i}", capacity=capacity,
            display_name=f"{prefix}{i}", queue_timeout=5)
        agent = world.SeatAgent(cfg)
        agent.register()
        agents.append(agent)
    threads = [threading.Thread(target=a.queue) for a in agents]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    for a in agents:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not a.you.get("room_id"):
            a.heartbeat()
            time.sleep(0.05)
    assert all(a.you.get("room_id") for a in agents), \
        [a.you for a in agents]
    agents.sort(key=lambda a: a.slot)
    return agents


def _close_agents(agents):
    for a in agents:
        try:
            a.leave()
        except Exception:
            pass
        a.close()


class DisconnectLifecycleTests(unittest.TestCase):
    """E4: a dropped member is marked, survivors finish, rejoin is same-slot."""

    def _service(self):
        cfg = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(cfg)
        return svc, svc.start()

    def test_four_player_disconnect_survivors_commit_once_and_rejoin(self):
        svc, ep = self._service()
        agents = []
        try:
            agents = _room_agents(ep, 4, "drop4")
            for a in agents:
                a.start(sel=40)
            victim = agents[3]
            # The victim reported first, then drops mid-race.
            victim.results(1, finish_time_ms=60000, round_number=1)
            reply = victim.disconnect("link-down")
            room = reply["room"]
            member = next(m for m in room["members"] if m["slot"] == 3)
            self.assertTrue(member["disconnected"])
            self.assertEqual(room["connected"], 3)
            self.assertIsNone(reply["commit"])  # race continues, no commit yet
            survivor_view = agents[0].heartbeat()["you"]
            self.assertEqual({p["slot"] for p in survivor_view["participants"]},
                             {0, 1, 2})
            # Disconnect is idempotent (the client strips the reply's "ok").
            again = victim.disconnect("link-down")
            self.assertTrue(next(m for m in again["room"]["members"]
                                 if m["slot"] == 3)["disconnected"])

            commit = None
            for slot, position in ((0, 2), (1, 3), (2, 4)):
                commit = agents[slot].results(
                    position, finish_time_ms=position * 10000,
                    round_number=1)["commit"]
            self.assertEqual(commit["state"], "finished")
            self.assertTrue(commit["exactly_once"])
            by_slot = {r["slot"]: r for r in commit["results"]}
            # The dropped leader keeps its finish; survivors are ranked after it.
            self.assertEqual(
                (by_slot[3]["status"], by_slot[3]["position"]), ("finished", 1))
            self.assertEqual([by_slot[s]["position"] for s in (0, 1, 2)],
                             [2, 3, 4])

            # Replay of a survivor result returns the very same commit.
            replay = agents[0].results(2, finish_time_ms=20000,
                                        round_number=1)
            self.assertEqual(replay["commit"]["commit_id"],
                             commit["commit_id"])
            # A conflicting replay is refused, never a second commit.
            with self.assertRaises(GnError) as caught:
                agents[0].results(4, finish_time_ms=20000, round_number=1)
            self.assertEqual(caught.exception.code, "result_conflict")

            # Rejoin: same slot, committed row visible, commit untouched.
            rejoined = victim.rejoin()
            self.assertEqual(victim.slot, 3)
            self.assertEqual(rejoined["committed"]["position"], 1)
            self.assertEqual(rejoined["committed"]["status"], "finished")
            self.assertEqual(rejoined["commit"]["commit_id"],
                             commit["commit_id"])
            self.assertFalse(next(
                m for m in rejoined["room"]["members"]
                if m["slot"] == 3)["disconnected"])
            self.assertEqual(next(
                m for m in rejoined["room"]["members"]
                if m["slot"] == 3)["rejoin_count"], 1)

            # Everyone connected can requeue into round 2.
            for a in agents:
                a.requeue()
            self.assertEqual(agents[0].heartbeat()["room"]["round"], 2)
        finally:
            _close_agents(agents)
            svc.stop()

    def test_four_player_drop_before_reporting_is_dnf_and_late_is_kept(self):
        svc, ep = self._service()
        agents = []
        try:
            agents = _room_agents(ep, 4, "drop4b")
            for a in agents:
                a.start(sel=40)
            victim = agents[2]
            victim.disconnect("link-down")
            commit = None
            # Reported positions skip the dropped cabinet's slot result (4);
            # the commit normalises them to a 1..3 permutation.
            for slot, position in ((0, 1), (1, 2), (3, 4)):
                commit = agents[slot].results(
                    position, finish_time_ms=position * 1000,
                    round_number=1)["commit"]
            self.assertEqual(commit["state"], "finished")
            by_slot = {r["slot"]: r for r in commit["results"]}
            self.assertEqual(
                (by_slot[2]["status"], by_slot[2]["position"]), ("dnf", 0))
            self.assertEqual(by_slot[3]["position"], 3)  # reported 4 -> 3
            self.assertEqual(by_slot[3]["reported_position"], 4)

            rejoined = victim.rejoin()
            self.assertEqual(
                (rejoined["committed"]["status"],
                 rejoined["committed"]["position"]), ("dnf", 0))
            late = victim.results(4, finish_time_ms=90000, round_number=1)
            self.assertTrue(late["late"])
            self.assertEqual(late["commit"]["commit_id"],
                             commit["commit_id"])
            room = agents[0].heartbeat()["room"]
            member = next(m for m in room["members"] if m["slot"] == 2)
            self.assertEqual(len(member["late_results"]), 1)
            self.assertEqual(member["late_results"][0]["reported_position"], 4)
        finally:
            _close_agents(agents)
            svc.stop()

    def test_two_player_disconnect_commits_abandoned_and_rejoin_sees_it(self):
        svc, ep = self._service()
        agents = []
        try:
            agents = _room_agents(ep, 2, "drop2")
            for a in agents:
                a.start(sel=40)
            victim = agents[1]
            reply = victim.disconnect("link-down")
            commit = reply["commit"]
            self.assertIsNotNone(commit)
            self.assertEqual(commit["state"], "abandoned")
            self.assertTrue(commit["exactly_once"])
            # The survivor's later result is late; both rows stay dnf.
            late = agents[0].results(1, finish_time_ms=5000, round_number=1)
            self.assertTrue(late["late"])
            self.assertEqual(late["commit"]["commit_id"],
                             commit["commit_id"])
            by_slot = {r["slot"]: r for r in commit["results"]}
            self.assertEqual([by_slot[s]["status"] for s in (0, 1)],
                             ["dnf", "dnf"])

            rejoined = victim.rejoin()
            self.assertEqual(victim.slot, 1)
            self.assertEqual(rejoined["committed"]["status"], "dnf")
            self.assertEqual(rejoined["commit"]["commit_id"],
                             commit["commit_id"])
            for a in agents:
                a.requeue()
            self.assertEqual(agents[0].heartbeat()["room"]["round"], 2)
        finally:
            _close_agents(agents)
            svc.stop()

    def test_heartbeat_auto_rejoins_a_dropped_member_same_slot(self):
        svc, ep = self._service()
        agents = []
        try:
            agents = _room_agents(ep, 4, "drop-hb")
            for a in agents:
                a.start(sel=40)
            victim = agents[1]
            slot_before = victim.slot
            victim.disconnect("link-down")
            reply = victim.heartbeat()
            self.assertTrue(reply["rejoined"])
            self.assertEqual(victim.slot, slot_before)
            self.assertIsNotNone(victim.last_rejoin)
            member = next(m for m in victim.room["members"]
                          if m["slot"] == slot_before)
            self.assertFalse(member["disconnected"])
            self.assertEqual(member["rejoin_count"], 1)
        finally:
            _close_agents(agents)
            svc.stop()

    def test_relay_survivors_keep_replicating_after_member_bye(self):
        svc, ep = self._service()
        agents = []
        socks = []
        try:
            agents = _room_agents(ep, 4, "drop-relay")
            room_id = int(agents[0].room_id, 16)
            key = bytes.fromhex(agents[0].you["relay"]["key"])
            for _ in range(4):
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.bind(("127.0.0.1", 0))
                s.settimeout(2.0)
                s.sendto(TunnelCodec.hello(room_id, key),
                         ("127.0.0.1", ep["relay_port"]))
                data, _ = s.recvfrom(4096)
                _t, _r, status, _p = TunnelCodec.decode(data)
                self.assertEqual(status, TUNNEL_OK)
                socks.append(s)
            # Member 3 leaves the relay; the other three keep talking.
            socks[3].sendto(TunnelCodec.bye(room_id),
                            ("127.0.0.1", ep["relay_port"]))
            time.sleep(0.3)
            relay = svc.status()["relay"]
            room = next(r for r in relay["rooms"]
                        if r["room_id"] == room_id)
            self.assertEqual(len(room["members"]), 3)
            for i, s in enumerate(socks[:3]):
                frame = b"\x0f\x00\x1f" + bytes([i]) * 28
                s.sendto(TunnelCodec.data(room_id, i + 1, frame),
                         ("127.0.0.1", ep["relay_port"]))
            received = 0
            for s in socks[:3]:
                for _ in range(2):
                    data, _ = s.recvfrom(4096)
                    ttype, got_room, _seq, payload = TunnelCodec.decode(data)
                    if ttype == TUNNEL_TYPE_DATA and got_room == room_id \
                            and payload:
                        received += 1
            self.assertEqual(received, 3 * 2)
            socks[3].settimeout(0.3)
            with self.assertRaises(socket.timeout):
                socks[3].recvfrom(4096)
        finally:
            for s in socks:
                s.close()
            _close_agents(agents)
            svc.stop()

    def test_ttl_expiry_marks_member_and_survivors_commit(self):
        now = [1000.0]
        auth = RoomAuthority(clock=lambda: now[0], member_ttl=45.0)
        peers = []
        for i in range(4):
            peer_id, secret = peer_identity(f"ttl-{i}")
            auth.register_peer(peer_id, secret, f"T{i}")
            peers.append((peer_id, secret))
            auth.queue(peer_id, secret, mode="world", capacity=4,
                       display_name=f"T{i}")
        room_id = auth.room_for_peer(peers[0][0]).room_id
        for peer_id, secret in peers:
            auth.start(peer_id, secret, "%08x" % room_id, sel=40)
        # Survivors stay fresh; slot 3 goes silent.
        now[0] += 40.0
        for peer_id, secret in peers[:3]:
            auth.heartbeat(peer_id, secret, "%08x" % room_id)
        now[0] += 6.0  # slot 3 silent 46 s > TTL; survivors silent 6 s
        reply = auth.heartbeat(peers[0][0], peers[0][1],
                               "%08x" % room_id)
        member = next(m for m in reply["room"]["members"] if m["slot"] == 3)
        self.assertTrue(member["disconnected"])
        commit = None
        for slot, (peer_id, secret) in enumerate(peers[:3]):
            commit = auth.results(peer_id, secret, "%08x" % room_id,
                                  slot + 1, (slot + 1) * 1000, 1)["commit"]
        self.assertEqual(commit["state"], "finished")
        by_slot = {r["slot"]: r for r in commit["results"]}
        self.assertEqual(by_slot[3]["status"], "dnf")
        self.assertEqual([by_slot[s]["position"] for s in range(3)],
                         [1, 2, 3])


class RoomReuseTests(unittest.TestCase):
    """A peer identity reused across sessions resolves its live room.

    A room that finished/closed stays in the authority table for late
    queries, and a player's peer identity is derived from a stable seed, so
    the next session of the same player finds the old room first unless the
    lookup skips closed rooms and prefers the live membership.
    """

    def _auth(self, now):
        return RoomAuthority(clock=lambda: now[0], member_ttl=30.0)

    def _pair(self):
        return [peer_identity("reuse-a"), peer_identity("reuse-b")]

    def _form(self, auth, peers):
        """Queue both peers; return the new room id (hex) or None."""
        room_id = None
        for peer_id, secret in peers:
            reply = auth.queue(peer_id, secret, capacity=2)
            if reply.get("room"):
                room_id = reply["room"]["room_id"]
        return room_id

    def test_reused_peer_identity_resolves_live_room_not_closed_one(self):
        now = [1000.0]
        auth = self._auth(now)
        peers = self._pair()
        for peer_id, secret in peers:
            auth.register_peer(peer_id, secret)
        first = self._form(auth, peers)
        self.assertIsNotNone(first)
        for peer_id, secret in peers:
            auth.disconnect(peer_id, secret, first)
        self.assertEqual(auth.get_room(first).state, "closed")
        second = self._form(auth, peers)
        self.assertIsNotNone(second)
        self.assertNotEqual(second, first)
        # The lookup and join's heartbeat (no room id) see the live room.
        self.assertEqual(auth.room_for_peer(peers[0][0]).room_id,
                         int(second, 16))
        reply = auth.heartbeat(peers[0][0], peers[0][1])
        self.assertEqual(reply["room"]["room_id"], second)

    def test_leave_uses_live_room_after_identity_reuse(self):
        now = [1000.0]
        auth = self._auth(now)
        peers = self._pair()
        for peer_id, secret in peers:
            auth.register_peer(peer_id, secret)
        first = self._form(auth, peers)
        for peer_id, secret in peers:
            auth.disconnect(peer_id, secret, first)
        second = self._form(auth, peers)
        auth.leave(peers[0][0], peers[0][1])
        room = auth.get_room(second)
        member = next(m for m in room.members.values()
                      if m.peer_id == peers[0][0])
        self.assertTrue(member.disconnected)
        # The closed room was not the one that received the leave.
        self.assertEqual(auth.get_room(first).state, "closed")

    def test_disconnect_rejoin_in_one_room_still_resolves(self):
        now = [1000.0]
        auth = self._auth(now)
        peers = self._pair()
        for peer_id, secret in peers:
            auth.register_peer(peer_id, secret)
        room_id = self._form(auth, peers)
        auth.disconnect(peers[0][0], peers[0][1], room_id)
        self.assertEqual(auth.room_for_peer(peers[0][0]).room_id,
                         int(room_id, 16))
        auth.rejoin(peers[0][0], peers[0][1], room_id, slot=0)
        reply = auth.heartbeat(peers[0][0], peers[0][1])
        self.assertEqual(reply["room"]["room_id"], room_id)

    def test_closed_rooms_are_purged_after_ttl_and_relay_released(self):
        now = [1000.0]
        relay = GnRelay(bind="127.0.0.1", port=0, clock=lambda: now[0])
        relay.start()
        auth = RoomAuthority(relay=relay, clock=lambda: now[0],
                             member_ttl=30.0, room_ttl=60.0)
        peers = self._pair()
        try:
            for peer_id, secret in peers:
                auth.register_peer(peer_id, secret)
            room_id = self._form(auth, peers)
            for peer_id, secret in peers:
                auth.disconnect(peer_id, secret, room_id)
            self.assertEqual(auth.get_room(room_id).state, "closed")
            # The room's relay table goes with it; nothing can join a dead room.
            self.assertIsNone(relay.room_snapshot(int(room_id, 16)))
            now[0] += 61.0
            auth._expire(now[0])
            self.assertIsNone(auth.get_room(room_id))
            self.assertEqual(auth.snapshot()["rooms"], [])
        finally:
            relay.stop()


class OnlineSessionDisconnectTests(unittest.TestCase):
    def test_session_disconnect_suppresses_auto_rejoin_until_rejoin(self):
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        sessions = []
        procs = []
        try:
            with tempfile.TemporaryDirectory() as d:
                for i in range(4):
                    root = os.path.join(d, f"seat{i}")
                    game, saves_f, saves_g, ini = _session_tree(root)
                    cfg = world.WorldConfig(
                        enabled=True, service="0", host="127.0.0.1",
                        control_port=ep["control_port"],
                        relay_port=ep["relay_port"], peer_seed=f"sess-drop-{i}",
                        capacity=4, display_name=f"D{i}", queue_timeout=5,
                        heartbeat_seconds=0.2, netns=False)
                    sessions.append(world.OnlineSession(
                        cfg, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                        ini_path=ini))
                threads = [threading.Thread(target=s.enter) for s in sessions]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=8)
                sessions.sort(key=lambda s: s.agent.slot)
                for s in sessions:
                    procs.append(s.spawn(
                        [sys.executable, "-c", "import time; time.sleep(30)"],
                        paths_env(), sessions[0]._paths["game_dir"] or d))
                for s in sessions:
                    s.race_start(sel=40)

                victim = sessions[3]
                victim.disconnect("link-down")
                self.assertTrue(victim.snapshot()["intentional_disconnect"])
                time.sleep(0.9)  # several heartbeats: must NOT auto-rejoin
                room = sessions[0].agent.heartbeat()["room"]
                member = next(m for m in room["members"] if m["slot"] == 3)
                self.assertTrue(member["disconnected"])

                commit = None
                for slot, s in enumerate(sessions[:3]):
                    commit = s.submit_result(
                        slot + 1, finish_time_ms=(slot + 1) * 1000,
                        round_number=1)["commit"]
                self.assertEqual(commit["state"], "finished")
                self.assertEqual({r["slot"]: r["status"]
                                  for r in commit["results"]}[3], "dnf")

                rejoined = victim.rejoin()
                self.assertEqual(victim.agent.slot, 3)
                self.assertEqual(rejoined["committed"]["status"], "dnf")
                self.assertFalse(
                    victim.snapshot()["intentional_disconnect"])
                late = victim.submit_result(4, finish_time_ms=9000,
                                            round_number=1)
                self.assertTrue(late["late"])
                self.assertEqual(late["commit"]["commit_id"],
                                 commit["commit_id"])
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=5)
                    except Exception:
                        p.kill()
            for s in sessions:
                s.close()
            svc.stop()


class LanSeatTests(unittest.TestCase):
    """E3: direct-LAN seat preparation gives unique Cabinet IDs 0..N-1."""

    def _seat_tree(self, root):
        game, saves_f, saves_g, ini = _session_tree(root)
        os.makedirs(os.path.join(saves_f, "TestMode"), exist_ok=True)
        record = tm.Record.factory()
        record.set("credits", 7)
        tm.safe_write(record, os.path.join(saves_f, "TestMode",
                                           "testmode_100.bin"))
        return root

    def test_lan_plan_unique_cabinet_ids_ips_and_macs(self):
        for capacity in (2, 4):
            plan = world.lan_seat_plan(capacity, 7)
            self.assertEqual([p["cabinet_id"] for p in plan],
                             list(range(capacity)))
            self.assertEqual([p["pcb_id"] for p in plan],
                             list(range(1, capacity + 1)))
            self.assertEqual([p["ip"] for p in plan],
                             [world.seat_ip(i) for i in range(capacity)])
            self.assertEqual(len({p["mac"] for p in plan}), capacity)
            self.assertEqual(len({p["peer_seed"] for p in plan}), capacity)
            self.assertTrue(all(p["group"] == 7 for p in plan))
        with self.assertRaises(world.WorldError):
            world.lan_seat_plan(3, 0)
        with self.assertRaises(world.WorldError):
            world.lan_seat_plan(4, 256)

    def test_prepare_and_verify_four_seats_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            dirs = [self._seat_tree(os.path.join(d, f"seat{i}"))
                    for i in range(4)]
            result = world.prepare_lan_seats(dirs, group=7)
            self.assertEqual(result["group"], 7)
            self.assertEqual(result["capacity"], 4)
            verified = result["verified"]
            self.assertEqual([s["cabinet_id"] for s in verified["seats"]],
                             [0, 1, 2, 3])
            self.assertEqual([s["identity"]["ini_ip"]
                              for s in verified["seats"]],
                             [world.seat_ip(i) for i in range(4)])
            for slot, seat_dir in enumerate(dirs):
                rec = tm.Record.from_file(os.path.join(
                    seat_dir, "saves", "F", "TestMode", "testmode_100.bin"))
                self.assertEqual(rec.get("cabinet_id"), slot)
                self.assertEqual(rec.get("lan_group"), 7)
                self.assertEqual(rec.get("credits"), 7)  # preserved
                ini_path = os.path.join(seat_dir, "game", "mkdxhook.ini")
                cfg = world.read_config(ini_path)
                self.assertEqual(cfg.capacity, 4)
                self.assertEqual(cfg.mode, "lan")
                self.assertEqual(cfg.peer_seed, f"arcadegdx-lan-slot{slot}")
            # Verify alone (read-only) agrees; wrong expected group fails.
            self.assertTrue(world.verify_lan_seats(dirs, group=7)["ok"])
            with self.assertRaises(world.WorldError):
                world.verify_lan_seats(dirs, group=8)

    def test_prepare_two_seats_and_refusals(self):
        with tempfile.TemporaryDirectory() as d:
            dirs = [self._seat_tree(os.path.join(d, f"seat{i}"))
                    for i in range(2)]
            result = world.prepare_lan_seats(dirs, group=0)
            self.assertEqual(result["capacity"], 2)
            with self.assertRaises(world.WorldError) as caught:
                world.prepare_lan_seats([dirs[0], dirs[0]], group=0)
            self.assertIn("duplicate seat data folder",
                          str(caught.exception))
            three = dirs + [self._seat_tree(os.path.join(d, "seatX"))]
            with self.assertRaises(world.WorldError):
                world.prepare_lan_seats(three, group=0)
            with self.assertRaises(world.WorldError):
                world.prepare_lan_seats(dirs, group=256)

    def test_direct_prepare_leaves_online_matching_alone(self):
        with tempfile.TemporaryDirectory() as d:
            dirs = [self._seat_tree(os.path.join(d, f"seat{i}"))
                    for i in range(2)]
            for seat_dir in dirs:
                world.set_ini_option(
                    os.path.join(seat_dir, "game", "mkdxhook.ini"),
                    "Options", "OnlineMatching", "0")
            world.prepare_lan_seats(dirs, group=0)
            for seat_dir in dirs:
                cfg = world.read_config(os.path.join(
                    seat_dir, "game", "mkdxhook.ini"))
                self.assertFalse(cfg.enabled)  # direct LAN: no authority

    def test_prepare_authority_shape_holds_the_room(self):
        with tempfile.TemporaryDirectory() as d:
            dirs = [self._seat_tree(os.path.join(d, f"seat{i}"))
                    for i in range(4)]
            result = world.prepare_lan_seats(dirs, group=0,
                                             authority="192.168.1.50")
            self.assertEqual(result["authority"], "192.168.1.50")
            self.assertEqual(result["capacity"], 4)
            for slot, seat_dir in enumerate(dirs):
                cfg = world.read_config(os.path.join(
                    seat_dir, "game", "mkdxhook.ini"))
                self.assertTrue(cfg.enabled)          # OnlineMatching = 1
                self.assertEqual(cfg.service, "0")    # authority is external
                self.assertEqual(cfg.host, "192.168.1.50")
                self.assertEqual(cfg.bind, "127.0.0.1")
                self.assertEqual(cfg.capacity, 4)
                self.assertEqual(cfg.mode, "lan")
                self.assertEqual(cfg.peer_seed, f"arcadegdx-lan-slot{slot}")
            with self.assertRaises(world.WorldError):
                world.prepare_lan_seats(dirs, group=0, authority="  ")

    def test_verify_detects_duplicate_cabinet_id(self):
        with tempfile.TemporaryDirectory() as d:
            dirs = [self._seat_tree(os.path.join(d, f"seat{i}"))
                    for i in range(2)]
            world.prepare_lan_seats(dirs, group=3)
            # Operator copies seat 1's records over seat 2's: both Cabinet ID 0.
            for drive in ("F", "G"):
                tdir = os.path.join(dirs[1], "saves", drive, "TestMode")
                for name in os.listdir(tdir):
                    if name.startswith("testmode_") and name.endswith(".bin"):
                        path = os.path.join(tdir, name)
                        rec = tm.Record.from_file(path)
                        rec.set("cabinet_id", 0)
                        tm.safe_write(rec, path)
            with self.assertRaises(world.WorldError) as caught:
                world.verify_lan_seats(dirs, group=3)
            self.assertIn("Cabinet ID 0", str(caught.exception))


class OnlineSessionTests(unittest.TestCase):
    def test_session_enter_prepare_and_launch_env_without_netns(self):
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        with tempfile.TemporaryDirectory() as d:
            sessions = []
            results = {}
            try:
                for i in range(2):
                    root = os.path.join(d, f"seat{i}")
                    game = os.path.join(root, "game")
                    cfgdir = os.path.join(game, "Data", "System", "Config")
                    os.makedirs(cfgdir)
                    with open(os.path.join(cfgdir, "NetConfig.csv"), "wb") as f:
                        f.write(NETCONFIG)
                    saves_f = os.path.join(root, "saves", "F")
                    saves_g = os.path.join(root, "saves", "G")
                    ini = os.path.join(game, "mkdxhook.ini")
                    with open(ini, "w", encoding="utf-8") as f:
                        f.write("[Options]\nOnlineMatching = 1\n[Network]\n"
                                "IP = 192.168.112.11\n")
                    cfg = world.WorldConfig(
                        enabled=True, service="0", host="127.0.0.1",
                        control_port=ep["control_port"],
                        relay_port=ep["relay_port"], peer_seed=f"session-{i}",
                        capacity=2, display_name=f"S{i}", queue_timeout=5,
                        heartbeat_seconds=0.2, netns=False)
                    session = world.OnlineSession(
                        cfg, game_dir=game, saves_f=saves_f,
                        saves_g=saves_g, ini_path=ini)
                    sessions.append((session, root, game, ini))

                def enter(idx):
                    try:
                        results[idx] = sessions[idx][0].enter()
                    except Exception as exc:  # pragma: no cover - assertion below
                        results[idx] = exc

                threads = [threading.Thread(target=enter, args=(i,))
                           for i in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=8)
                self.assertTrue(all(isinstance(results.get(i), dict)
                                    for i in range(2)), results)
                self.assertEqual({results[i]["room_id"] for i in range(2)},
                                 {results[0]["room_id"]})
                self.assertEqual({results[i]["slot"] for i in range(2)}, {0, 1})

                proc = sessions[0][0].spawn(
                    [sys.executable, "-c",
                     "import os,sys; open(sys.argv[1],'w').write("
                     "os.environ['MKDX_NETWORK_IP']+'|'+os.environ['MKDX_NETWORK_GATEWAY'])",
                     os.path.join(sessions[0][1], "env.txt")],
                    paths_env(), sessions[0][2])
                self.assertEqual(proc.wait(timeout=5), 0)
                with open(os.path.join(sessions[0][1], "env.txt")) as fh:
                    written = fh.read()
                slot = results[0]["slot"]
                self.assertEqual(written,
                                 f"{world.seat_ip(slot)}|192.168.112.254")

                # Prepared guest files hold the room's group/slot.
                slot1 = results[1]["slot"]
                rec = tm.Record.from_file(os.path.join(
                    sessions[1][1], "saves", "F", "TestMode",
                    os.listdir(os.path.join(sessions[1][1], "saves", "F",
                                            "TestMode"))[0]))
                self.assertEqual(rec.get("lan_group"), results[1]["group"])
                self.assertEqual(rec.get("cabinet_id"), slot1)
                with open(sessions[1][3], encoding="utf-8") as fh:
                    ini_text = fh.read()
                self.assertIn(f"IP = {world.seat_ip(slot1)}", ini_text)
            finally:
                for session, *_ in sessions:
                    session.close()
                svc.stop()


def paths_env():
    env = os.environ.copy()
    return env


def _session_tree(root):
    game = os.path.join(root, "game")
    cfgdir = os.path.join(game, "Data", "System", "Config")
    os.makedirs(cfgdir)
    with open(os.path.join(cfgdir, "NetConfig.csv"), "wb") as fh:
        fh.write(NETCONFIG)
    saves_f = os.path.join(root, "saves", "F")
    saves_g = os.path.join(root, "saves", "G")
    ini = os.path.join(game, "mkdxhook.ini")
    with open(ini, "w", encoding="utf-8") as fh:
        fh.write("[Options]\nOnlineMatching = 1\n[Network]\n"
                 "IP = 192.168.112.11\n")
    return game, saves_f, saves_g, ini


def _netns_available():
    try:
        chk = world._doctor()
    except Exception:
        return False
    return bool(chk.get("netns_ok")) and bool(chk.get("dev_net_tun"))


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class NetnsMeshTests(unittest.TestCase):
    @unittest.skipUnless(_netns_available(),
                         "rootless unshare -Urn + /dev/net/tun unavailable")
    def test_seat_banapass_server_is_reachable_on_guest_loopback(self):
        """The card server must run inside the seat netns, not the host's.

        The launcher-side server binds the host's 127.0.0.1; the guest lives
        in its own network namespace, whose loopback is a different one, so
        the hook's WinHTTP calls fail with error 12029 unless the seat serves
        the same [Banapass] port inside its own namespace.
        """
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        with tempfile.TemporaryDirectory() as d:
            sessions = []
            ports = []
            try:
                for i in range(2):
                    root = os.path.join(d, f"seat{i}")
                    game, saves_f, saves_g, ini = _session_tree(root)
                    port = _free_port()
                    ports.append(port)
                    with open(ini, "a", encoding="utf-8") as fh:
                        fh.write(f"[Banapass]\nEnabled = 1\n"
                                 f"ServerPort = {port}\n")
                    cfg = world.WorldConfig(
                        enabled=True, service="0", host="127.0.0.1",
                        control_port=ep["control_port"],
                        relay_port=ep["relay_port"], peer_seed=f"card-{i}",
                        capacity=2, display_name=f"C{i}", queue_timeout=5,
                        heartbeat_seconds=0.2, netns=True)
                    sessions.append((world.OnlineSession(
                        cfg, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                        ini_path=ini), root, game))

                def enter(i):
                    sessions[i][0].enter()

                threads = [threading.Thread(target=enter, args=(i,))
                           for i in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=8)

                procs = []
                seat_env = paths_env()
                seat_env["ARCADEGDX_DATA"] = d
                for i, (session, root, game) in enumerate(sessions):
                    out = os.path.join(root, "card.json")
                    script = (
                        "import sys,urllib.request;"
                        f"r=urllib.request.urlopen("
                        f"'http://127.0.0.1:{ports[i]}/server/getStatus',"
                        "timeout=5);"
                        "open(sys.argv[1],'w').write(r.read().decode())")
                    procs.append((session.spawn(
                        [sys.executable, "-c", script, out],
                        seat_env, game), out))
                for proc, out in procs:
                    self.assertEqual(proc.wait(timeout=15), 0)
                    with open(out, encoding="utf-8") as fh:
                        reply = json.load(fh)
                    self.assertEqual(reply[0], 0)
            finally:
                for session, *_ in sessions:
                    session.close()
                svc.stop()

    @unittest.skipUnless(_netns_available(),
                         "rootless unshare -Urn + /dev/net/tun unavailable")
    def test_seat_camera_feeder_is_reachable_on_guest_loopback(self):
        """The camera feeder must run inside the seat netns, not the host's.

        The loader connects to 127.0.0.1:<[Camera] Port>; inside a seat
        namespace that loopback is the namespace's own, so the host feeder
        (started by play.py) is invisible and the stream never connects
        unless the seat helper serves the port there.  A fake ffmpeg emits one
        YUY2 frame so the guest reads a real frame over the in-namespace TCP
        feeder.
        """
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        with tempfile.TemporaryDirectory() as d:
            sessions = []
            ports = []
            fakebin = os.path.join(d, "bin")
            os.makedirs(fakebin)
            ffmpeg = os.path.join(fakebin, "ffmpeg")
            with open(ffmpeg, "w", encoding="utf-8") as fh:
                fh.write("#!/usr/bin/env python3\n"
                         "import sys\n"
                         f"sys.stdout.buffer.write(b'\\x80' * {camera.FRAME})\n")
            os.chmod(ffmpeg, 0o755)
            try:
                for i in range(2):
                    root = os.path.join(d, f"seat{i}")
                    game, saves_f, saves_g, ini = _session_tree(root)
                    port = _free_port()
                    ports.append(port)
                    with open(ini, "a", encoding="utf-8") as fh:
                        fh.write(f"[General]\nCamera = 1\n[Camera]\n"
                                 f"Device = /dev/null\nPort = {port}\n")
                    cfg = world.WorldConfig(
                        enabled=True, service="0", host="127.0.0.1",
                        control_port=ep["control_port"],
                        relay_port=ep["relay_port"], peer_seed=f"cam-{i}",
                        capacity=2, display_name=f"V{i}", queue_timeout=5,
                        heartbeat_seconds=0.2, netns=True)
                    sessions.append((world.OnlineSession(
                        cfg, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                        ini_path=ini), root, game))

                def enter(i):
                    sessions[i][0].enter()

                threads = [threading.Thread(target=enter, args=(i,))
                           for i in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=8)

                procs = []
                seat_env = paths_env()
                seat_env["ARCADEGDX_DATA"] = d
                seat_env["PATH"] = (fakebin + os.pathsep
                                    + seat_env.get("PATH", ""))
                for i, (session, root, game) in enumerate(sessions):
                    out = os.path.join(root, "frame.bin")
                    script = (
                        "import socket,sys\n"
                        f"s=socket.create_connection(('127.0.0.1',{ports[i]}),"
                        "timeout=10)\n"
                        "data=b''\n"
                        f"need={camera.FRAME}\n"
                        "while len(data)<need:\n"
                        "    chunk=s.recv(need-len(data))\n"
                        "    if not chunk:\n"
                        "        break\n"
                        "    data+=chunk\n"
                        "open(sys.argv[1],'wb').write(data)\n")
                    procs.append((session.spawn(
                        [sys.executable, "-c", script, out],
                        seat_env, game), out))
                for proc, out in procs:
                    self.assertEqual(proc.wait(timeout=20), 0)
                    with open(out, "rb") as fh:
                        frame = fh.read()
                    self.assertEqual(len(frame), camera.FRAME)
                    self.assertEqual(set(frame), {0x80})
            finally:
                for session, *_ in sessions:
                    session.close()
                svc.stop()

    @unittest.skipUnless(_netns_available(),
                         "rootless unshare -Urn + /dev/net/tun unavailable")
    def test_online_session_spawn_uses_netns_helper_and_seat_env(self):
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        with tempfile.TemporaryDirectory() as d:
            sessions = []
            results = {}
            try:
                for i in range(2):
                    root = os.path.join(d, f"seat{i}")
                    game, saves_f, saves_g, ini = _session_tree(root)
                    cfg = world.WorldConfig(
                        enabled=True, service="0", host="127.0.0.1",
                        control_port=ep["control_port"],
                        relay_port=ep["relay_port"], peer_seed=f"live-{i}",
                        capacity=2, display_name=f"L{i}", queue_timeout=5,
                        heartbeat_seconds=0.2, netns=True)
                    sessions.append((world.OnlineSession(
                        cfg, game_dir=game, saves_f=saves_f, saves_g=saves_g,
                        ini_path=ini), root, game))

                def enter(i):
                    try:
                        results[i] = sessions[i][0].enter()
                    except Exception as exc:  # pragma: no cover
                        results[i] = exc

                threads = [threading.Thread(target=enter, args=(i,))
                           for i in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=8)
                self.assertTrue(all(isinstance(results.get(i), dict)
                                    for i in range(2)), results)
                procs = []
                for i, (session, root, game) in enumerate(sessions):
                    out = os.path.join(root, "netns.txt")
                    script = ("import os,socket,sys,subprocess;"
                              "ip=subprocess.run(['ip','-4','-o','addr','show','eth0'],"
                              "capture_output=True,text=True).stdout;"
                              "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);"
                              "s.bind(('0.0.0.0',20199));s.close();"
                              "open(sys.argv[1],'w').write("
                              "os.environ['MKDX_NETWORK_IP']+'|'+ip)")
                    proc = session.spawn(
                        [sys.executable, "-c", script, out],
                        paths_env(), game)
                    procs.append((proc, out))
                for i, (session, _root, _game) in enumerate(sessions):
                    proc, out = procs[i]
                    self.assertEqual(proc.wait(timeout=10), 0)
                    with open(out, encoding="utf-8") as fh:
                        text = fh.read()
                    slot = results[i]["slot"]
                    self.assertTrue(text.startswith(
                        world.seat_ip(slot) + "|"), text)
                    self.assertIn(f"inet {world.seat_ip(slot)}/24", text)
                    snap = session.snapshot()
                    self.assertIsNotNone(snap["bridge"])
            finally:
                for session, *_ in sessions:
                    session.close()
                svc.stop()

    @unittest.skipUnless(_netns_available(),
                         "rootless unshare -Urn + /dev/net/tun unavailable")
    def test_four_seat_tap_netns_discovery_and_session_over_relay(self):
        base = world.WorldConfig(
            enabled=True, service="1", host="127.0.0.1", bind="127.0.0.1",
            control_port=0, relay_port=0)
        svc = world.WorldService(base)
        ep = svc.start()
        agents = []
        seats = []
        outdir = tempfile.mkdtemp(prefix="agdx-world-mesh-")
        try:
            for i in range(4):
                cfg = world.WorldConfig(
                    enabled=True, service="0", host="127.0.0.1",
                    control_port=ep["control_port"],
                    relay_port=ep["relay_port"], peer_seed=f"netns-{i}",
                    capacity=4, display_name=f"N{i}", queue_timeout=5)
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
            # Queue calls raced: slots follow arrival order, not creation
            # order, so drive the mesh in seat order.
            self.assertEqual(sorted(a.slot for a in agents), [0, 1, 2, 3])
            agents.sort(key=lambda a: a.slot)
            for i, agent in enumerate(agents):
                script = os.path.join(outdir, f"guest{i}.py")
                with open(script, "w", encoding="utf-8") as f:
                    f.write(MESH_GUEST)
                out = os.path.join(outdir, f"out{i}.json")
                seat = world.start_seat_process(
                    [sys.executable, script, str(agent.slot),
                     str(agent.group), out],
                    os.environ.copy(), ROOT, agent.slot)
                relay = agent.you["relay"]
                bridge = world.RelayBridge(
                    "127.0.0.1", int(relay["port"]),
                    int(relay["room_id"], 16),
                    bytes.fromhex(relay["key"]), seat.tap_fd, seat.tap_name)
                seat.tap_fd = -1  # ownership moves to the bridge
                bridge.hello()
                bridge.start()
                seats.append((seat, bridge, out))
            for seat, _bridge, _out in seats:
                seat.go()
            for i, (seat, bridge, out) in enumerate(seats):
                self.assertEqual(seat.wait(timeout=15), 0, f"guest {i}")
                with open(out, encoding="utf-8") as fh:
                    data = json.load(fh)
                expect_peers = sorted(world.seat_ip(j) for j in range(4)
                                      if j != i)
                self.assertEqual(data["peers"], expect_peers)
                self.assertEqual(data["received"], expect_peers)
                snap = bridge.snapshot()
                self.assertGreater(snap["frames_in"], 0)
                self.assertGreater(snap["frames_out"], 0)
                self.assertEqual(snap["peer_slots"],
                                 [j for j in range(4) if j != i])
        finally:
            for seat, bridge, _out in seats:
                bridge.stop()
                if seat.poll() is None:
                    seat.kill()
                seat.close()
                seat.close_tap()
            for a in agents:
                a.leave()
                a.close()
            svc.stop()
            shutil.rmtree(outdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
