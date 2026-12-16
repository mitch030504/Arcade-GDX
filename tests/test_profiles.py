"""Host tests for named game profiles (agdx/profiles.py and the --profile wiring).

Run: python3 -m unittest discover -s tests
     or python3 tests/test_profiles.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import paths, profiles  # noqa: E402

BASE_INI = "[Options]\nNarrator = 1\n"


class ProfileStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, "data")
        self.game = os.path.join(self.data, "game")
        os.makedirs(self.game)
        with open(os.path.join(self.game, "mkdxhook.ini"), "w", encoding="utf-8") as f:
            f.write(BASE_INI)
        self.saved = (paths.DATA, paths.GAME)
        self.saved_profile = paths.PROFILE
        paths.DATA, paths.GAME = self.data, self.game
        paths.use_profile("")

    def tearDown(self):
        paths.DATA, paths.GAME = self.saved
        paths.use_profile(self.saved_profile)
        self.tmp.cleanup()

    def profile_dir(self, name):
        return os.path.join(self.data, "profiles", name)

    # ---------------------------------------------------------------- names
    def test_validate_names(self):
        self.assertEqual(profiles.validate(""), "")
        self.assertEqual(profiles.validate("default"), "")
        self.assertEqual(profiles.validate("Default"), "")
        self.assertEqual(profiles.validate("Player-2"), "Player-2")
        self.assertEqual(profiles.validate("a.b_c-1"), "a.b_c-1")
        for bad in ("../x", "a/b", "a\\b", "a b", ".hidden", "trailing.", "quo\"te",
                    "ação", "-p1", "x" * (profiles.MAX_NAME + 1), "con", "LPT1"):
            with self.assertRaises(profiles.ProfileError, msg=bad):
                profiles.validate(bad)

    def test_find_is_case_insensitive(self):
        profiles.create("Player-1")
        self.assertEqual(profiles.find("player-1"), "Player-1")
        with self.assertRaises(profiles.ProfileError):
            profiles.create("player-1")

    # ---------------------------------------------------------------- paths
    def test_default_profile_paths_are_unchanged(self):
        self.assertEqual(paths.INI, os.path.join(self.game, "mkdxhook.ini"))
        self.assertEqual(paths.PFX, os.path.join(self.data, "pfx"))
        self.assertEqual(paths.SAVES_F, os.path.join(self.data, "saves", "F"))
        self.assertEqual(paths.SAVES_G, os.path.join(self.data, "saves", "G"))
        self.assertIsNone(paths.hook_ini())

    def test_profile_selects_ini_saves_and_prefix(self):
        os.makedirs(self.profile_dir("p1"))
        paths.use_profile("p1")
        self.assertEqual(paths.PROFILE, "p1")
        self.assertEqual(paths.INI, os.path.join(self.profile_dir("p1"), "mkdxhook.ini"))
        self.assertEqual(paths.SAVES_F, os.path.join(self.profile_dir("p1"), "saves", "F"))
        self.assertEqual(paths.SAVES_G, os.path.join(self.profile_dir("p1"), "saves", "G"))
        # no pfx of its own yet: the data folder's (already set up) prefix is used
        self.assertEqual(paths.PFX, os.path.join(self.data, "pfx"))
        hook = paths.hook_ini()
        self.assertIsNotNone(hook)
        self.assertTrue(hook.endswith("mkdxhook.ini"))
        if not paths.WINDOWS:
            self.assertTrue(hook.startswith("Z:"), hook)
            self.assertEqual(hook[2:].replace("\\", "/"), paths.INI)   # Wine's Z: is /
        # an own pfx folder switches the prefix
        os.makedirs(os.path.join(self.profile_dir("p1"), "pfx"))
        paths.use_profile("p1")
        self.assertEqual(paths.PFX, os.path.join(self.profile_dir("p1"), "pfx"))
        # and "default" always goes back to the data folder
        paths.use_profile("default")
        self.assertEqual(paths.PROFILE, "")
        self.assertEqual(paths.INI, os.path.join(self.game, "mkdxhook.ini"))

    def test_invalid_profile_name_is_refused(self):
        for bad in ("../x", "a/b", ".hidden"):
            with self.assertRaises(ValueError):
                paths.use_profile(bad)

    # ---------------------------------------------------------------- store
    def test_create_seeds_settings_and_folders(self):
        root = profiles.create("p1")
        self.assertEqual(root, self.profile_dir("p1"))
        self.assertTrue(os.path.isfile(os.path.join(root, "mkdxhook.ini")))
        self.assertTrue(os.path.isdir(os.path.join(root, "saves", "F")))
        self.assertTrue(os.path.isdir(os.path.join(root, "saves", "G")))
        with open(os.path.join(root, "mkdxhook.ini"), encoding="utf-8") as f:
            self.assertEqual(f.read(), BASE_INI)
        self.assertEqual(profiles.names(), ["p1"])
        with self.assertRaises(profiles.ProfileError):
            profiles.create("p1")

    def test_create_from_another_profile_and_copy_saves(self):
        profiles.create("p1")
        with open(os.path.join(self.profile_dir("p1"), "saves", "F", "testmode_1.bin"), "wb") as f:
            f.write(b"x")
        profiles.create("p2", source="p1", copy_saves=True)
        self.assertTrue(os.path.isfile(os.path.join(self.profile_dir("p2"), "saves", "F", "testmode_1.bin")))
        profiles.create("p3", source="p1")
        self.assertFalse(os.path.exists(os.path.join(self.profile_dir("p3"), "saves", "F", "testmode_1.bin")))
        with self.assertRaises(profiles.ProfileError):
            profiles.create("p4", source="missing")

    def test_duplicate_from_default(self):
        os.makedirs(os.path.join(self.data, "saves", "G"), exist_ok=True)
        with open(os.path.join(self.data, "saves", "G", "testmode_9.bin"), "wb") as f:
            f.write(b"y")
        profiles.duplicate("", "copy")
        self.assertTrue(os.path.isfile(os.path.join(self.profile_dir("copy"), "saves", "G", "testmode_9.bin")))

    def test_rename_and_remove(self):
        profiles.create("p1")
        profiles.rename("p1", "p2")
        self.assertEqual(profiles.names(), ["p2"])
        with self.assertRaises(profiles.ProfileError):
            profiles.rename("p2", "default")
        profiles.remove("p2")                      # only the settings file: no force needed
        self.assertEqual(profiles.names(), [])
        with self.assertRaises(profiles.ProfileError):
            profiles.remove("default")

    def test_remove_with_saves_needs_force(self):
        profiles.create("p1")
        with open(os.path.join(self.profile_dir("p1"), "saves", "F", "save.bin"), "wb") as f:
            f.write(b"z")
        with self.assertRaises(profiles.ProfileError):
            profiles.remove("p1")
        profiles.remove("p1", force=True)
        self.assertEqual(profiles.names(), [])

    def test_prefix_toggle(self):
        profiles.create("p1")
        self.assertEqual(profiles.prefix_kind("p1"), "shared")
        self.assertEqual(profiles.set_prefix("p1", True), "own")
        self.assertTrue(os.path.isdir(os.path.join(self.profile_dir("p1"), "pfx")))
        with open(os.path.join(self.profile_dir("p1"), "pfx", "system.reg"), "w", encoding="utf-8") as f:
            f.write("x")
        with self.assertRaises(profiles.ProfileError):
            profiles.set_prefix("p1", False)
        self.assertEqual(profiles.set_prefix("p1", False, force=True), "shared")
        with self.assertRaises(profiles.ProfileError):
            profiles.set_prefix("", True)

    def test_ensure_seeds_a_missing_ini(self):
        os.makedirs(os.path.join(self.profile_dir("p1"), "saves", "F"))
        ini = profiles.ensure("p1")
        self.assertTrue(os.path.isfile(ini))
        with open(ini, encoding="utf-8") as f:
            self.assertEqual(f.read(), BASE_INI)

    def test_summary(self):
        profiles.create("p1")
        s = profiles.summary("p1")
        self.assertEqual(s["name"], "p1")
        self.assertEqual(s["prefix"], "shared")
        self.assertTrue(s["ini"])
        self.assertEqual(profiles.summary("")["name"], "default")


class ProfileCliTests(unittest.TestCase):
    """The --data / --profile wiring in a fresh process (paths are read at import)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = os.path.join(self.tmp.name, "data")
        os.makedirs(os.path.join(self.data, "game"))
        with open(os.path.join(self.data, "game", "mkdxhook.ini"), "w", encoding="utf-8") as f:
            f.write(BASE_INI)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, profile=None):
        env = {k: v for k, v in os.environ.items()
               if k not in ("ARCADEGDX_DATA", "RECOMPLAUNCHER_DATA", "ARCADEGDX_PROFILE")}
        if profile is not None:
            env["ARCADEGDX_PROFILE"] = profile
        cmd = [sys.executable, os.path.join(ROOT, "run.py"), "--data", self.data, *args]
        return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)

    def test_cli_create_list_and_active_marker(self):
        r = self.run_cli("profiles", "create", "p1")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("--profile", "p1", "profiles", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("* p1", r.stdout)
        r = self.run_cli("profiles", "list")
        self.assertIn("* default", r.stdout)
        r = self.run_cli("--profile", "default", "profiles", "list")
        self.assertIn("* default", r.stdout)

    def test_cli_unknown_profile_is_refused(self):
        r = self.run_cli("--profile", "nope", "profiles", "list")
        self.assertEqual(r.returncode, 2)
        self.assertIn("does not exist", r.stderr)
        r = self.run_cli("--profile", "../x", "profiles", "list")
        self.assertEqual(r.returncode, 2)
        r = self.run_cli("--profile")
        self.assertEqual(r.returncode, 2)

    def test_cli_profile_from_environment(self):
        self.run_cli("profiles", "create", "p1")
        r = self.run_cli("profiles", "list", profile="p1")
        self.assertIn("* p1", r.stdout)

    def test_cli_profile_name_case_uses_the_existing_folder(self):
        self.run_cli("profiles", "create", "Player-1")
        r = self.run_cli("--profile", "player-1", "profiles", "list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("* Player-1", r.stdout)

    def test_cli_manage_profile(self):
        r = self.run_cli("profiles", "create", "p1")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("profiles", "prefix", "p1", "--own")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("own", r.stdout)
        r = self.run_cli("profiles", "duplicate", "p1", "p2", "--own-prefix")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("profiles", "rename", "p2", "p3")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("profiles", "show", "p3")
        self.assertIn("prefix: own", r.stdout)
        r = self.run_cli("profiles", "delete", "p3", "--force")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("deleted", r.stdout)
        r = self.run_cli("profiles", "delete", "default", "--force")
        self.assertEqual(r.returncode, 1)

    def test_default_data_layout_is_unchanged(self):
        code = ("from agdx import paths; "
                "print(paths.INI); print(paths.PFX); print(paths.SAVES_F); print(paths.CARDS)")
        env = {k: v for k, v in os.environ.items()
               if k not in ("ARCADEGDX_DATA", "RECOMPLAUNCHER_DATA", "ARCADEGDX_PROFILE")}
        env["ARCADEGDX_DATA"] = self.data
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], os.path.join(self.data, "game", "mkdxhook.ini"))
        self.assertEqual(lines[1], os.path.join(self.data, "pfx"))
        self.assertEqual(lines[2], os.path.join(self.data, "saves", "F"))
        self.assertEqual(lines[3], os.path.join(self.data, "cards"))


if __name__ == "__main__":
    unittest.main()
