"""Serves camera frames from the cabinet camera to the loader.

The loader (`bngrw.dll`, a Win32 PE inside Wine) cannot open `/dev/video0`
itself, so this thread captures with ffmpeg and streams fixed-size YUY2
640x480 frames over `127.0.0.1:9202`. The loader's virtual IMFMediaStream
reads them; without a feeder it falls back to a static test card.

Only started on Linux/Wine when `[General] Camera = 1`. Device and port come
from `[Camera] Device` / `[Camera] Port`.
"""
import configparser
import os
import shutil
import socket
import subprocess
import threading
import time

from . import paths

W, H = 640, 480
FRAME = W * H * 2


def _log(msg):
    line = time.strftime("%H:%M:%S ") + f"camera: {msg}"
    try:
        os.makedirs(os.path.dirname(paths.SERVER_LOG), exist_ok=True)
        with open(paths.SERVER_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _ini(ini_path=""):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        c.read(ini_path or paths.INI, encoding="utf-8")
    except configparser.Error:
        pass
    return c


class CameraServer:
    def __init__(self, device, port):
        self.device = device
        self.port = port
        self.sock = None
        self.conn = None
        self.proc = None
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        """Bind now (so callers can rely on the port) and accept in a thread."""
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", self.port))
            s.listen(1)
            s.settimeout(1.0)
        except OSError as e:
            _log(f"nao consegui abrir 127.0.0.1:{self.port}: {e}")
            s.close()
            return None
        self.sock = s
        self.thread.start()
        return self

    def _run(self):
        s = self.sock
        while not self.stop:
            try:
                conn, _ = s.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.conn = conn
            try:
                self._stream(conn)
            finally:
                self.conn = None
                try:
                    conn.close()
                except OSError:
                    pass

    def _stream(self, conn):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
               "-f", "v4l2", "-framerate", "30",
               "-video_size", f"{W}x{H}", "-pix_fmt", "yuyv422",
               "-i", self.device, "-vf", f"scale={W}:{H}",
               "-f", "rawvideo", "-pix_fmt", "yuyv422", "-"]
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL)
        except OSError as e:
            _log(f"ffmpeg nao iniciou: {e}")
            return
        self.proc = p
        _log(f"feeder conectado em 127.0.0.1:{self.port} ({self.device})")
        try:
            conn.settimeout(5.0)
            while not self.stop:
                data = p.stdout.read(FRAME)
                if len(data) < FRAME:
                    break
                conn.sendall(data)
        except OSError:
            pass
        finally:
            try:
                p.terminate()
                p.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    p.kill()
                except OSError:
                    pass
            try:
                p.stdout.close()
            except OSError:
                pass
            self.proc = None

    def close(self):
        self.stop = True
        if self.conn:
            try:
                self.conn.close()
            except OSError:
                pass
        if self.proc:
            try:
                self.proc.terminate()
            except OSError:
                pass
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass


def seat_config(ini_path=""):
    """(device, port) a seat must serve inside its network namespace, or None.

    ``[General] Camera = 1`` enables the feeder; ``[Camera] Device``/``Port``
    select the capture device and the TCP port the loader dials (defaults
    ``/dev/video0`` / 9202).  Returns None when the camera is off or the INI is
    unreadable.  In netns mode the launcher's host-loopback feeder is
    unreachable, so the seat helper starts this one inside the namespace.
    """
    c = _ini(ini_path)
    try:
        if c.getint("General", "Camera", fallback=0) != 1:
            return None
    except ValueError:
        return None
    device = c.get("Camera", "Device", fallback="/dev/video0")
    try:
        port = c.getint("Camera", "Port", fallback=9202)
    except ValueError:
        port = 9202
    if not 1 <= port <= 65535:
        return None
    return device, port


def start_server(device, port):
    """Start the feeder on this loopback; None when it cannot run."""
    if paths.WINDOWS:
        return None
    if not shutil.which("ffmpeg"):
        _log("ffmpeg ausente; usando o cartao de teste")
        return None
    return CameraServer(device, port).start()


def start():
    """Start the feeder on Linux/Wine when enabled, else return None."""
    if paths.WINDOWS:
        return None
    conf = seat_config()
    if conf is None:
        return None
    return start_server(*conf)
