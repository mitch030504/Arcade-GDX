"""The native part of the Linux release, staged by packaging/build-linux.sh.

The dry run copies a fake runtime and fake DXVK libraries into a temporary
directory: no PyInstaller, no AppImage, no game and no 274 MB binary.
"""
import hashlib
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "packaging", "build-linux.sh")
DXVK_SONAMES = ("libdxvk_d3d10core.so.0", "libdxvk_dxgi.so.0",
                "libdxvk_d3d11.so.0", "libdxvk_d3d9.so.0")


def write_elf(path, bits=32, mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cls = 1 if bits == 32 else 2
    machine = b"\x03\x00" if bits == 32 else b"\x3e\x00"
    with open(path, "wb") as f:
        f.write(b"\x7fELF" + bytes([cls, 1, 1, 0]) + b"\0" * 8
                + b"\x02\x00" + machine + b"\x01\x00\x00\x00" + b"\0" * 52)
    os.chmod(path, mode)
    return path


class PackagingCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.mkdx = os.path.join(self.root, "mkdx-x64-wt")
        self.stage = os.path.join(self.root, "stage")

    def runtime(self, bits=32):
        return write_elf(os.path.join(self.mkdx, "build-check32",
                                     "mariokartdx-linux"), bits=bits)

    def dxvk(self, lane="lib32"):
        d = os.path.join(self.mkdx, "third_party", "dxvk-native", lane)
        os.makedirs(d, exist_ok=True)
        for name in DXVK_SONAMES:
            with open(os.path.join(d, name), "wb") as f:
                f.write(b"\x7fELF" + b"\0" * 60)
        return d

    def run_script(self, *args):
        env = dict(os.environ, NATIVE_STAGE_DIR=self.stage)
        for key in ("NATIVE_RUNTIME", "NATIVE_DXVK_DIR", "NATIVE_STRIP", "DRY_RUN"):
            env.pop(key, None)
        return subprocess.run(["bash", SCRIPT, *args], cwd=ROOT, env=env,
                              text=True, capture_output=True)

    def test_dry_run_stages_runtime_dxvk_manifest_and_notices(self):
        runtime = self.runtime()
        self.dxvk()
        with open(os.path.join(self.mkdx, "LICENSE"), "w") as f:
            f.write("MIT\n")
        os.makedirs(os.path.join(self.mkdx, "platform", "linux"))
        with open(os.path.join(self.mkdx, "platform", "linux",
                               "DXVK-LICENSE.txt"), "w") as f:
            f.write("zlib\n")
        with open(os.path.join(self.mkdx, "third_party", "dxvk-native",
                               "README.md"), "w") as f:
            f.write("DXVK Native\n")

        res = self.run_script("--dry-run", "--no-native-strip",
                              f"--with-native={runtime}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("DRY RUN", res.stdout)

        staged = os.path.join(self.stage, "native", "mariokartdx-linux")
        self.assertTrue(os.access(staged, os.X_OK))
        for name in DXVK_SONAMES:
            self.assertTrue(os.path.exists(os.path.join(
                self.stage, "third_party", "dxvk-native", "lib32", name)), name)
        for rel in ("native/LICENSE-mariokartdx.txt",
                    "third_party/dxvk-native/DXVK-LICENSE.txt",
                    "third_party/dxvk-native/README.md"):
            self.assertTrue(os.path.exists(os.path.join(self.stage, rel)), rel)

        with open(staged, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        with open(os.path.join(self.stage, "native", "manifest.txt")) as f:
            manifest = f.read()
        self.assertIn("elf_lane=lib32", manifest)
        self.assertIn(f"sha256={digest}", manifest)
        self.assertIn("libdxvk_dxgi.so.0", manifest)

    def test_64_bit_runtime_uses_the_lib64_lane(self):
        runtime = self.runtime(bits=64)
        dxvk = self.dxvk("lib64")
        res = self.run_script("--dry-run", "--no-native-strip",
                              f"--with-native={runtime}", f"--native-dxvk={dxvk}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.path.isdir(os.path.join(
            self.stage, "third_party", "dxvk-native", "lib64")))
        with open(os.path.join(self.stage, "native", "manifest.txt")) as f:
            self.assertIn("elf_lane=lib64", f.read())

    def test_not_an_elf_is_refused(self):
        text = os.path.join(self.mkdx, "build-check32", "mariokartdx-linux")
        os.makedirs(os.path.dirname(text))
        with open(text, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(text, 0o755)
        res = self.run_script("--dry-run", f"--with-native={text}")
        self.assertEqual(res.returncode, 2)
        self.assertIn("not an i386 or x86-64 ELF", res.stderr)

    def test_missing_dxvk_is_refused(self):
        runtime = self.runtime()
        res = self.run_script("--dry-run", f"--with-native={runtime}")
        self.assertEqual(res.returncode, 2)
        self.assertIn("DXVK Native directory not found", res.stderr)

    def test_dry_run_without_native_writes_nothing(self):
        res = self.run_script("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("--with-native", res.stdout)
        self.assertFalse(os.path.exists(self.stage))


if __name__ == "__main__":
    unittest.main()
