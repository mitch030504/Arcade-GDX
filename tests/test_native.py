"""Host tests for the native Linux backend (agdx/native.py) and its play wiring.

No game, no Wine, no Vulkan and no long route: the runtime is a fake ELF file
and every launch is only the argv/env construction.
"""
import configparser
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agdx import native, paths, play, prepare


def write_elf(path, payload=None, mode=0o755, bits=32):
    if payload is None:
        cls = 1 if bits == 32 else 2
        machine = b"\x03\x00" if bits == 32 else b"\x3e\x00"
        payload = (b"\x7fELF" + bytes([cls, 1, 1, 0]) + b"\0" * 8
                   + b"\x02\x00" + machine + b"\x01\x00\x00\x00" + b"\0" * 52)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(payload)
    os.chmod(path, mode)
    return path


def write_ini(text):
    fd, path = tempfile.mkstemp(suffix=".ini")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class IniCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def ini(self, text=""):
        path = os.path.join(self.root, "mkdxhook.ini")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def elf(self, rel="mariokartdx-linux"):
        return write_elf(os.path.join(self.root, rel))

    def game_dir(self):
        d = os.path.join(self.root, "game")
        os.makedirs(d, exist_ok=True)
        write_elf(os.path.join(d, paths.GAME_EXE), payload=b"MZ" + b"\0" * 64)
        return d


class TestBackendSetting(IniCase):
    def test_parse_backend(self):
        self.assertEqual(native.parse_backend(""), (native.WINE, None))
        self.assertEqual(native.parse_backend("wine"), (native.WINE, None))
        self.assertEqual(native.parse_backend(" NATIVE "), (native.NATIVE, None))
        backend, error = native.parse_backend("vulkan")
        self.assertEqual(backend, native.WINE)
        self.assertIn("vulkan", error)

    def test_read_settings_defaults(self):
        s = native.read_settings(self.ini("[General]\n"))
        self.assertEqual(s, {"backend": "wine", "binary": ""})

    def test_read_settings_values(self):
        s = native.read_settings(self.ini(
            "[General]\nBackend = native\n[Native]\nBinary = /opt/mkdx/mariokartdx-linux\n"))
        self.assertEqual(s["backend"], "native")
        self.assertEqual(s["binary"], "/opt/mkdx/mariokartdx-linux")

    def test_environment_overrides_ini(self):
        ini = self.ini("[General]\nBackend = wine\n")
        with mock.patch.dict(os.environ, {"ARCADEGDX_BACKEND": "native"}):
            self.assertEqual(native.backend(ini), native.NATIVE)
            self.assertTrue(native.enabled(ini))
        with mock.patch.dict(os.environ, {"ARCADEGDX_BACKEND": "bogus"}):
            self.assertEqual(native.backend(ini), native.WINE)
            self.assertIn("bogus", native.backend_warning(ini))

    def test_invalid_ini_value_falls_back_to_wine(self):
        ini = self.ini("[General]\nBackend = dxvk\n")
        self.assertEqual(native.backend(ini), native.WINE)
        self.assertIn("dxvk", native.backend_warning(ini))


class TestBinaryValidation(IniCase):
    def test_validate(self):
        good = self.elf()
        self.assertIsNone(native.validate_binary(good))
        self.assertIn("does not exist", native.validate_binary(os.path.join(self.root, "nope")))
        self.assertIn("not a file", native.validate_binary(self.root))
        noexec = write_elf(os.path.join(self.root, "noexec"), mode=0o644)
        self.assertIn("not executable", native.validate_binary(noexec))
        text = os.path.join(self.root, "text")
        with open(text, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(text, 0o755)
        self.assertIn("not an ELF", native.validate_binary(text))
        self.assertIn("no path", native.validate_binary(""))

    def test_elf_summary(self):
        self.assertEqual(native.elf_summary(self.elf()), "ELF 32-bit LSB executable")
        self.assertEqual(native.elf_summary(os.path.join(self.root, "none")), "")

    def test_dxvk_lane_follows_the_elf_class(self):
        self.assertEqual(native.dxvk_lane(self.elf()), "lib32")
        self.assertEqual(native.dxvk_lane(
            write_elf(os.path.join(self.root, "elf64"), bits=64)), "lib64")
        self.assertEqual(native.dxvk_lane(os.path.join(self.root, "none")), "lib32")


class TestBinaryDiscovery(IniCase):
    def env(self, **kw):
        e = {"PATH": "/usr/bin"}
        e.update(kw)
        return e

    def test_bundled_copy(self):
        write_elf(os.path.join(self.root, "install", "native", native.BINARY_NAME))
        path, origin = native.find_binary(os.path.join(self.root, "install"),
                                          self.ini(), self.env())
        self.assertEqual(origin, "bundled")
        self.assertTrue(path.endswith(native.BINARY_NAME))

    def test_bundled_native_dir_precedes_bin_and_sibling(self):
        install = os.path.join(self.root, "install")
        bundled = write_elf(os.path.join(install, "native", native.BINARY_NAME))
        write_elf(os.path.join(install, "bin", native.BINARY_NAME))
        write_elf(os.path.join(self.root, "mkdx-x64-wt", "build-check32",
                               native.BINARY_NAME))
        path, origin = native.find_binary(install, self.ini(), self.env())
        self.assertEqual((path, origin), (bundled, "bundled"))

    def test_candidate_order_is_env_ini_bundled_sibling(self):
        install = os.path.join(self.root, "install")
        env = self.env(ARCADEGDX_NATIVE_BINARY="/env-linux")
        ini = self.ini("[Native]\nBinary = /ini-linux\n")
        got = native.binary_candidates(install, ini, env)
        self.assertEqual([origin for origin, _ in got],
                         ["environment", "[Native] Binary", "bundled", "bundled",
                          "sibling checkout"])
        self.assertEqual([path for _, path in got[2:]],
                         [os.path.join(install, "native", native.BINARY_NAME),
                          os.path.join(install, "bin", native.BINARY_NAME),
                          os.path.join(self.root, "mkdx-x64-wt", "build-check32",
                                       native.BINARY_NAME)])

    def test_sibling_checkout(self):
        install = os.path.join(self.root, "arcade-gdx")
        os.makedirs(install)
        sibling = write_elf(os.path.join(self.root, "mkdx-x64-wt", "build-check32",
                                        native.BINARY_NAME))
        path, origin = native.find_binary(install, self.ini(), self.env())
        self.assertEqual((path, origin), (sibling, "sibling checkout"))

    def test_ini_wins_over_auto_detection(self):
        bundled = write_elf(os.path.join(self.root, "install", "native", native.BINARY_NAME))
        chosen = self.elf("chosen-linux")
        ini = self.ini(f"[Native]\nBinary = {chosen}\n")
        self.assertEqual(native.find_binary(os.path.join(self.root, "install"), ini, self.env())[0],
                         chosen)
        self.assertNotEqual(native.find_binary(os.path.join(self.root, "install"), ini,
                                               self.env())[0], bundled)

    def test_env_wins_over_ini(self):
        env_bin = self.elf("env-linux")
        ini_bin = self.elf("ini-linux")
        ini = self.ini(f"[Native]\nBinary = {ini_bin}\n")
        path, origin = native.find_binary(self.root, ini,
                                          self.env(ARCADEGDX_NATIVE_BINARY=env_bin))
        self.assertEqual((path, origin), (env_bin, "environment"))

    def test_invalid_explicit_path_is_an_error_not_a_fallback(self):
        write_elf(os.path.join(self.root, "install", "native", native.BINARY_NAME))
        ini = self.ini("[Native]\nBinary = /missing/mariokartdx-linux\n")
        with self.assertRaises(native.NativeError) as ctx:
            native.find_binary(os.path.join(self.root, "install"), ini, self.env())
        self.assertIn("does not exist", str(ctx.exception))
        self.assertIn("[Native] Binary", str(ctx.exception))

    def test_nothing_found_lists_the_search(self):
        with self.assertRaises(native.NativeError) as ctx:
            native.find_binary(os.path.join(self.root, "install"), self.ini(), self.env())
        msg = str(ctx.exception)
        self.assertIn("no native Linux runtime", msg)
        self.assertIn("ARCADEGDX_NATIVE_BINARY", msg)
        self.assertIn("build-check32", msg)


class TestEnvMapping(IniCase):
    def parse(self, text):
        c = configparser.ConfigParser(interpolation=None, strict=False)
        c.read_string(text)
        return c

    def test_shipped_defaults(self):
        c = self.parse("")
        env = native.env_overrides(c)
        self.assertEqual((env["ES3_WIDTH"], env["ES3_HEIGHT"]), ("1360", "768"))
        self.assertEqual((env["ES3_OUTPUT_WIDTH"], env["ES3_OUTPUT_HEIGHT"]), ("1360", "768"))
        self.assertEqual(env["ES3_UI_ASPECT"], "pillarbox")
        self.assertEqual(env["ES3_FFB_ENABLE"], "0")
        self.assertNotIn("ES3_FFB_GAIN", env)
        self.assertEqual(env["ES3_DINPUT_DEADZONE"], "12")

    def test_ultrawide_stretch_and_fullscreen(self):
        env = native.env_overrides(self.parse(
            "[Video]\nCustomResolution = 3440x1440\nUIAspect = stretch\nBorderless = 0\n"))
        self.assertEqual((env["ES3_WIDTH"], env["ES3_HEIGHT"]), ("3440", "1440"))
        self.assertEqual((env["ES3_OUTPUT_WIDTH"], env["ES3_OUTPUT_HEIGHT"]), ("3440", "1440"))
        self.assertEqual(env["ES3_UI_ASPECT"], "stretch")
        self.assertEqual(env["ES3_FULLSCREEN"], "1")

    def test_invalid_resolution_uses_cabinet_default(self):
        env = native.env_overrides(self.parse("[Video]\nCustomResolution = 999x1\n"))
        self.assertEqual((env["ES3_WIDTH"], env["ES3_HEIGHT"]), ("1360", "768"))

    def test_borderless_mapping(self):
        self.assertNotIn("ES3_FULLSCREEN",
                         native.env_overrides(self.parse("[Video]\nBorderless = auto\n")))
        for value in ("0", "1"):
            self.assertEqual(native.env_overrides(
                self.parse(f"[Video]\nBorderless = {value}\n"))["ES3_FULLSCREEN"], "1")

    def test_force_feedback(self):
        env = native.env_overrides(self.parse("[Force]\nEnabled = 1\nGain = 55\n"))
        self.assertEqual(env["ES3_FFB_ENABLE"], "1")
        self.assertEqual(env["ES3_FFB_GAIN"], "5500")
        env = native.env_overrides(self.parse("[Force]\nEnabled = 0\nGain = 55\n"))
        self.assertEqual(env["ES3_FFB_ENABLE"], "0")
        self.assertNotIn("ES3_FFB_GAIN", env)
        env = native.env_overrides(self.parse("[Force]\nEnabled = 1\nGain = 250\n"))
        self.assertEqual(env["ES3_FFB_GAIN"], "10000")

    def test_camera_maps_device_rotation_mirror_only_when_enabled(self):
        env = native.env_overrides(self.parse(
            "[Camera]\nDevice = /dev/video4\nRotation = 180\nMirror = 1\n"))
        self.assertNotIn("ES3_CAMERA_DEV", env)
        env = native.env_overrides(self.parse(
            "[General]\nCamera = 1\n[Camera]\nDevice = /dev/video4\nRotation = 180\nMirror = 1\n"))
        self.assertEqual(env["ES3_CAMERA_DEV"], "/dev/video4")
        self.assertEqual(env["ES3_CAM_ROTATION"], "180")
        self.assertEqual(env["ES3_CAM_MIRROR"], "1")
        env = native.env_overrides(self.parse(
            "[General]\nCamera = 1\n[Camera]\nRotation = 45\n"))
        self.assertEqual(env["ES3_CAM_ROTATION"], "0")
        # TeknoParrot's NamCam default is Mirror = 1, so an INI without the key
        # mirrors; an explicit 0 still wins.
        env = native.env_overrides(self.parse("[General]\nCamera = 1\n"))
        self.assertEqual(env["ES3_CAM_MIRROR"], "1")
        self.assertEqual(env["ES3_CAM_ROTATION"], "0")
        env = native.env_overrides(self.parse(
            "[General]\nCamera = 1\n[Camera]\nMirror = 0\n"))
        self.assertEqual(env["ES3_CAM_MIRROR"], "0")

    def test_deadzone_clamped_and_prefer_wheel(self):
        env = native.env_overrides(self.parse("[Analog]\nDeadzonePercent = 99\n"))
        self.assertEqual(env["ES3_DINPUT_DEADZONE"], "50")
        env = native.env_overrides(self.parse("[Analog]\nDeadzonePercent = -4\n"))
        self.assertEqual(env["ES3_DINPUT_DEADZONE"], "0")
        self.assertEqual(native.env_overrides(self.parse(""))["ES3_DINPUT_PREFER"], "wheel")
        self.assertNotIn("ES3_DINPUT_PREFER",
                         native.env_overrides(self.parse("[General]\nPreferWheel = 0\n")))

    def test_cabinet_network_ip(self):
        self.assertEqual(native.env_overrides(self.parse(
            "[Network]\nIP = 192.168.112.13\n"))["ES3_CABINET_NET"], "192.168.112.13")
        for bad in ("", "192.168.112", "192.168.112.999", "a.b.c.d"):
            self.assertNotIn("ES3_CABINET_NET", native.env_overrides(self.parse(
                f"[Network]\nIP = {bad}\n")))

    def test_skip_notice_and_testmode(self):
        env = native.env_overrides(self.parse("[Options]\nSkipNotice = 1\n"),
                                   testmode_dir="/data/native/testmode")
        self.assertEqual(env["ES3_SKIP_NOTICE"], "1")
        self.assertEqual(env["ES3_TESTMODE_DIR"], "/data/native/testmode")
        self.assertEqual(env["ES3_FFB_TESTMODE_DIR"], "/data/native/testmode")
        self.assertNotIn("ES3_TESTMODE_DIR", native.env_overrides(self.parse("")))

    def test_never_emits_wine_or_dxvk_variables(self):
        env = native.env_overrides(self.parse(
            "[Video]\nCustomResolution = 1920x1080\n[General]\nCamera = 1\n"))
        for key in env:
            self.assertTrue(key.startswith("ES3_"), key)
        for key in ("WINEPREFIX", "DXVK_HUD", "DXVK_WSI_DRIVER", "VK_ICD_FILENAMES"):
            self.assertNotIn(key, env)


class TestLaunchPlan(IniCase):
    def plan(self, ini_text="", base_env=None, testmode_dir=None):
        binary = self.elf()
        ini = self.ini(ini_text)
        return native.launch_plan(ini_path=ini, game_dir=self.game_dir(), binary=binary,
                                  base_env=base_env if base_env is not None else {},
                                  testmode_dir=testmode_dir)

    def test_argv_cwd_and_binary(self):
        plan = self.plan()
        self.assertEqual(plan.argv, [self.elf(), os.path.join(self.game_dir(), paths.GAME_EXE)])
        self.assertEqual(plan.cwd, self.game_dir())
        self.assertEqual(plan.origin, "argument")
        self.assertEqual(plan.env["ES3_WIDTH"], "1360")

    def test_wine_only_environment_is_dropped_and_user_vulkan_kept(self):
        plan = self.plan(base_env={
            "WINEPREFIX": "/home/u/.wine", "WINEDLLOVERRIDES": "d3d9=n,b",
            "WINESERVER": "/usr/bin/wineserver", "DXVK_HUD": "fps",
            "VK_ICD_FILENAMES": "/usr/share/vulkan/icd.d/radeon_icd.i686.json",
            "VK_DRIVER_FILES": "/usr/share/vulkan/icd.d/lvp_icd.i686.json",
            "DISPLAY": ":0"})
        for key in ("WINEPREFIX", "WINEDLLOVERRIDES", "WINESERVER"):
            self.assertNotIn(key, plan.env)
        self.assertEqual(plan.env["DXVK_HUD"], "fps")
        self.assertEqual(plan.env["VK_ICD_FILENAMES"],
                         "/usr/share/vulkan/icd.d/radeon_icd.i686.json")
        self.assertEqual(plan.env["VK_DRIVER_FILES"],
                         "/usr/share/vulkan/icd.d/lvp_icd.i686.json")
        self.assertEqual(plan.env["DXVK_WSI_DRIVER"], "SDL3")   # overridable default
        self.assertEqual(plan.warnings, [])

    def test_explicit_dxvk_wsi_is_kept(self):
        plan = self.plan(base_env={"DXVK_WSI_DRIVER": "X11", "DISPLAY": ":0"})
        self.assertEqual(plan.env["DXVK_WSI_DRIVER"], "X11")

    def test_explicit_es3_environment_wins(self):
        plan = self.plan(base_env={"ES3_WIDTH": "640", "ES3_HEIGHT": "480"})
        self.assertEqual((plan.env["ES3_WIDTH"], plan.env["ES3_HEIGHT"]), ("640", "480"))
        self.assertEqual(plan.env["ES3_OUTPUT_WIDTH"], "1360")

    def test_no_display_warns(self):
        plan = self.plan(base_env={})
        self.assertTrue(any("DISPLAY" in w for w in plan.warnings))
        plan = native.launch_plan(ini_path=self.ini(), game_dir=self.game_dir(),
                                  binary=self.elf(), base_env={"DISPLAY": ":0"})
        self.assertEqual(plan.warnings, [])

    def test_missing_game_executable(self):
        with self.assertRaises(native.NativeError) as ctx:
            native.launch_plan(ini_path=self.ini(), game_dir=self.root,
                               binary=self.elf(), base_env={})
        self.assertIn(paths.GAME_EXE, str(ctx.exception))

    def test_bad_explicit_binary(self):
        with self.assertRaises(native.NativeError):
            native.launch_plan(ini_path=self.ini(), game_dir=self.game_dir(),
                               binary=os.path.join(self.root, "nope"), base_env={})

    def test_base_env_binary_override(self):
        target = self.elf("env-linux")
        plan = native.launch_plan(ini_path=self.ini(), game_dir=self.game_dir(),
                                  base_env={"ARCADEGDX_NATIVE_BINARY": target,
                                            "DISPLAY": ":0"})
        self.assertEqual(plan.binary, target)
        self.assertEqual(plan.origin, "environment")

    def test_bundled_runtime_prepends_its_dxvk_to_the_library_path(self):
        install = os.path.join(self.root, "install")
        write_elf(os.path.join(install, "native", native.BINARY_NAME))
        dxvk = os.path.join(install, "third_party", "dxvk-native", "lib32")
        os.makedirs(dxvk)
        with mock.patch.object(native.paths, "INSTALL", install):
            plan = native.launch_plan(ini_path=self.ini(), game_dir=self.game_dir(),
                                      base_env={"LD_LIBRARY_PATH": "/opt/lib"})
        self.assertEqual(plan.origin, "bundled")
        self.assertEqual(plan.env["LD_LIBRARY_PATH"], dxvk + os.pathsep + "/opt/lib")

    def test_explicit_runtime_does_not_get_the_release_dxvk(self):
        install = os.path.join(self.root, "install")
        os.makedirs(os.path.join(install, "third_party", "dxvk-native", "lib32"))
        plan = native.launch_plan(ini_path=self.ini(), game_dir=self.game_dir(),
                                  binary=self.elf(), base_env={})
        self.assertEqual(plan.origin, "argument")
        self.assertNotIn("LD_LIBRARY_PATH", plan.env)


class TestTestModeTree(IniCase):
    def test_links_existing_record_dirs(self):
        f_dir = os.path.join(self.root, "saves", "F")
        g_dir = os.path.join(self.root, "saves", "G")
        os.makedirs(os.path.join(f_dir, "TestMode"))
        base = os.path.join(self.root, "native")
        tree = native.testmode_tree(base, f_dir, g_dir)
        self.assertEqual(tree, base)
        link = os.path.join(base, "FTestMode")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.path.realpath(link),
                         os.path.realpath(os.path.join(f_dir, "TestMode")))
        self.assertFalse(os.path.lexists(os.path.join(base, "GTestMode")))
        # Idempotent: a second call keeps the same link.
        self.assertEqual(native.testmode_tree(base, f_dir, g_dir), base)
        self.assertEqual(os.readlink(link),
                         os.path.join(f_dir, "TestMode"))

    def test_nothing_when_no_records(self):
        self.assertIsNone(native.testmode_tree(
            os.path.join(self.root, "native"),
            os.path.join(self.root, "saves", "F"), os.path.join(self.root, "saves", "G")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "native")))


class TestSaveSettings(IniCase):
    def test_keeps_comments_and_other_keys(self):
        ini = self.ini("; top comment\n[General]\nInputOnlyWhenFocused = 1\n"
                       "Backend = wine\n\n[Video]\nVSync = 1\n")
        native.save_settings(backend="native", binary="/opt/mkdx/mariokartdx-linux",
                             ini_path=ini)
        with open(ini, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("; top comment", text)
        self.assertIn("InputOnlyWhenFocused = 1", text)
        self.assertIn("Backend = native", text)
        self.assertIn("[Native]", text)
        self.assertIn("Binary = /opt/mkdx/mariokartdx-linux", text)
        self.assertIn("VSync = 1", text)
        # The value is in the right section.
        c = configparser.ConfigParser(interpolation=None)
        c.read(ini)
        self.assertEqual(c.get("General", "Backend"), "native")
        self.assertEqual(c.get("Native", "Binary"), "/opt/mkdx/mariokartdx-linux")
        self.assertEqual(c.get("Video", "VSync"), "1")

    def test_creates_from_shipped_default(self):
        ini = os.path.join(self.root, "game", "mkdxhook.ini")
        native.save_settings(backend="wine", binary="", ini_path=ini)
        self.assertTrue(os.path.exists(ini))
        c = configparser.ConfigParser(interpolation=None)
        c.read(ini)
        self.assertEqual(c.get("General", "Backend"), "wine")
        self.assertTrue(c.has_option("Native", "Binary"))
        # The shipped comments survived (the file came from hook/mkdxhook.ini).
        with open(ini, encoding="utf-8") as f:
            self.assertIn("Arcade GDX", f.read())


class TestPlayWiring(IniCase):
    def test_linux_cmd_native_skips_wine_drives(self):
        plan = native.NativePlan(["/x/mariokartdx-linux", "/g/MK_AGP3_FINAL.exe"],
                                 {"ES3_WIDTH": "1360"}, "/g", "/x/mariokartdx-linux",
                                 "test", [])
        with mock.patch.object(play.native, "enabled", return_value=True), \
                mock.patch.object(play.native, "testmode_tree", return_value=None), \
                mock.patch.object(play.native, "launch_plan", return_value=plan), \
                mock.patch.object(play, "link_drive") as link, \
                mock.patch.object(play.shutil, "which", return_value=None), \
                mock.patch.object(play, "option", return_value=0):
            cmd, env = play.linux_cmd()
        self.assertEqual(cmd, plan.argv)
        self.assertEqual(env, plan.env)
        link.assert_not_called()

    def test_linux_cmd_native_under_gamescope(self):
        plan = native.NativePlan(["/x/mariokartdx-linux", "/g/MK_AGP3_FINAL.exe"],
                                 {}, "/g", "/x/mariokartdx-linux", "test", [])
        with mock.patch.object(play.native, "enabled", return_value=True), \
                mock.patch.object(play.native, "testmode_tree", return_value=None), \
                mock.patch.object(play.native, "launch_plan", return_value=plan), \
                mock.patch.object(play.shutil, "which",
                                  side_effect=lambda n: "/usr/bin/gamescope" if n == "gamescope" else None), \
                mock.patch.object(play, "option", return_value=1), \
                mock.patch.object(play, "screen_size", return_value=(2560, 1440)), \
                mock.patch.object(play, "custom_resolution", return_value=(3440, 1440)), \
                mock.patch.object(play, "upscaler_settings", return_value=("off", 2)):
            cmd, _ = play.linux_cmd()
        self.assertEqual(cmd[:10], ["gamescope", "-w", "3440", "-h", "1440",
                                    "-W", "2560", "-H", "1440", "-f"])
        self.assertEqual(cmd[-2:], plan.argv)


class TestPrepareWiring(IniCase):
    def test_is_built_does_not_require_a_wine_prefix_in_native_mode(self):
        game = self.game_dir()
        mark = os.path.join(game, ".arcadegdx-build")
        with open(mark, "w") as f:
            f.write('{"build": %d}' % prepare.BUILD_VERSION)
        with mock.patch.object(prepare.paths, "GAME", game), \
                mock.patch.object(prepare.paths, "BUILD_MARK", mark), \
                mock.patch.object(prepare.paths, "PFX", os.path.join(self.root, "pfx")), \
                mock.patch.object(prepare, "prefix_ready", return_value=False), \
                mock.patch.object(native, "enabled", return_value=True):
            self.assertTrue(prepare.is_built())
        with mock.patch.object(prepare.paths, "GAME", game), \
                mock.patch.object(prepare.paths, "BUILD_MARK", mark), \
                mock.patch.object(prepare.paths, "PFX", os.path.join(self.root, "pfx")), \
                mock.patch.object(prepare, "prefix_ready", return_value=False), \
                mock.patch.object(native, "enabled", return_value=False):
            self.assertFalse(prepare.is_built())

    def test_install_loader_without_hook_keeps_the_ini(self):
        game = os.path.join(self.root, "game")
        os.makedirs(game)
        with mock.patch.object(prepare.paths, "GAME", game), \
                mock.patch.object(prepare.paths, "INI", os.path.join(game, "mkdxhook.ini")):
            prepare.install_loader(with_hook=False)
            self.assertTrue(os.path.exists(os.path.join(game, "mkdxhook.ini")))
            self.assertFalse(os.path.exists(os.path.join(game, "bngrw.dll")))
            self.assertFalse(os.path.exists(os.path.join(game, "mkdxinput.exe")))


class TestShippedDefaults(unittest.TestCase):
    def test_ini_ships_wine_backend_and_native_binary_key(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        c = configparser.ConfigParser(interpolation=None)
        c.optionxform = str
        c.read(os.path.join(root, "hook", "mkdxhook.ini"), encoding="utf-8")
        self.assertEqual(c.get("General", "Backend"), "wine")
        self.assertTrue(c.has_option("Native", "Binary"))
        self.assertEqual(c.get("Native", "Binary"), "")

    def test_settings_windows_expose_the_backend(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name, needles in (("agdx/config.py", ('"Backend"', '"Runtime nativo"')),
                              ("agdx/gui.py", ('"Backend"', '"Native runtime"'))):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                src = f.read()
            for needle in needles:
                self.assertIn(needle, src, f"{name}: {needle}")


if __name__ == "__main__":
    unittest.main()
