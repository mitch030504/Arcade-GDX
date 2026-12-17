"""Serves camera frames from the cabinet camera to the loader.

The loader (`bngrw.dll`, a Win32 PE inside Wine) cannot open `/dev/video0`
itself, so this thread captures with ffmpeg and streams fixed-size YUY2
640x480 frames over `127.0.0.1:9202`. The loader's virtual IMFMediaStream
reads them; without a feeder it falls back to a static test card.

Only started on Linux/Wine when `[General] Camera = 1`. Device and port come
from `[Camera] Device` / `[Camera] Port`.

Some UVC cameras (e.g. the Logitech Brio 500) deliver exact black frames in
the default "Aperture Priority" auto mode because `exposure_time_absolute` is
inactive there.  `[Camera] ManualExposure = 1` switches the device to manual
exposure (and optionally `ExposureAbsolute` / `Gain`) before capture; the
default 0 keeps the device's current settings untouched.
"""
import configparser
import fcntl
import os
import shutil
import socket
import struct
import subprocess
import threading
import time

# V4L2 controls used to leave the camera's black auto-exposure mode.
V4L2_CID_EXPOSURE_AUTO = 0x009A0901
V4L2_CID_EXPOSURE_ABSOLUTE = 0x009A0902
V4L2_CID_GAIN = 0x00980913
EXPOSURE_MANUAL = 1              # v4l2 menu: 1 = Manual Mode, 3 = Aperture Priority
EXPOSURE_MIN, EXPOSURE_MAX = 3, 2047
GAIN_MIN, GAIN_MAX = 0, 255
VIDIOC_S_CTRL = 0xC008561C      # _IOWR('V', 28, struct v4l2_control)
DEFAULT_EXPOSURE = 156          # uvcvideo default for exposure_time_absolute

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


def _int_opt(c, option):
    try:
        return c.getint("Camera", option, fallback=None)
    except ValueError:
        return None


def exposure_config(ini_path=""):
    """(manual, exposure, gain) from ``[Camera]``, defaults preserving behavior.

    ``ManualExposure = 0`` (default) returns ``(False, None, None)`` so the
    device keeps whatever exposure it has.  With ``ManualExposure = 1``,
    ``ExposureAbsolute`` defaults to the uvcvideo default and both values are
    clamped to the V4L2 ranges; ``Gain`` absent (or negative) leaves gain alone.
    """
    c = _ini(ini_path)
    try:
        manual = c.getint("Camera", "ManualExposure", fallback=0) == 1
    except ValueError:
        manual = False
    if not manual:
        return False, None, None
    exposure = _int_opt(c, "ExposureAbsolute")
    if exposure is None:
        exposure = DEFAULT_EXPOSURE
    exposure = max(EXPOSURE_MIN, min(EXPOSURE_MAX, exposure))
    gain = _int_opt(c, "Gain")
    if gain is not None and gain < 0:
        gain = None
    if gain is not None:
        gain = max(GAIN_MIN, min(GAIN_MAX, gain))
    return True, exposure, gain


def _set_ctrl(fd, cid, value):
    fcntl.ioctl(fd, VIDIOC_S_CTRL, struct.pack("=Ii", cid, value))


def apply_manual_exposure(device, exposure, gain=None):
    """Best-effort: put the UVC camera in manual exposure before capture.

    The order matters: ``auto_exposure`` must leave Aperture Priority before
    ``exposure_time_absolute`` accepts writes (it is inactive otherwise).
    Returns True when the device took manual mode; a missing device or
    control is logged and returns False so the feeder keeps running.
    """
    try:
        fd = os.open(device, os.O_RDWR | os.O_NONBLOCK)
    except OSError as e:
        _log(f"nao abri {device} para configurar exposicao: {e}")
        return False
    try:
        _set_ctrl(fd, V4L2_CID_EXPOSURE_AUTO, EXPOSURE_MANUAL)
        _set_ctrl(fd, V4L2_CID_EXPOSURE_ABSOLUTE, exposure)
        if gain is not None:
            _set_ctrl(fd, V4L2_CID_GAIN, gain)
    except OSError as e:
        _log(f"exposicao manual indisponivel em {device}: {e}")
        return False
    finally:
        os.close(fd)
    _log(f"exposicao manual em {device}: exposure={exposure}"
         + (f" gain={gain}" if gain is not None else ""))
    return True


class CameraServer:
    def __init__(self, device, port, exposure=(False, None, None)):
        self.device = device
        self.port = port
        self.exposure = exposure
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

    def _prepare_capture(self):
        """Apply the configured v4l2 controls before ffmpeg opens the device."""
        manual, exposure, gain = self.exposure
        if manual:
            apply_manual_exposure(self.device, exposure, gain)

    def _stream(self, conn):
        self._prepare_capture()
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


def start_server(device, port, ini_path=""):
    """Start the feeder on this loopback; None when it cannot run."""
    if paths.WINDOWS:
        return None
    if not shutil.which("ffmpeg"):
        _log("ffmpeg ausente; usando o cartao de teste")
        return None
    return CameraServer(device, port, exposure_config(ini_path)).start()


def start():
    """Start the feeder on Linux/Wine when enabled, else return None."""
    if paths.WINDOWS:
        return None
    conf = seat_config()
    if conf is None:
        return None
    return start_server(*conf)
