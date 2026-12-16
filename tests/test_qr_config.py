"""Host checks for the shipped camera QR defaults and settings hooks."""
import configparser
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestQrConfig(unittest.TestCase):
    def test_shipped_ini_has_qr_scan_defaults(self):
        c = configparser.ConfigParser(interpolation=None)
        c.read(os.path.join(ROOT, "hook", "mkdxhook.ini"), encoding="utf-8")
        self.assertEqual(c.getint("Camera", "QRScan"), 1)
        self.assertEqual(c.getint("Camera", "QRInterval"), 6)
        self.assertEqual(c.getint("Options", "PromoItems"), 1)

    def test_settings_window_exposes_qr_controls(self):
        with open(os.path.join(ROOT, "agdx", "config.py"), encoding="utf-8") as f:
            src = f.read()
        for needle in ('"QRScan"', '"QRInterval"', "Ler códigos QR pela câmera"):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()
