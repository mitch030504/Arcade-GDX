#!/usr/bin/env python3
"""Host tests for the seat-local Banapass server configuration.

The card server must run inside the seat's network namespace, so the seat
helper reads the same ``[Banapass]`` section the loader reads.  No game or
network is needed here.
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from agdx import server  # noqa: E402


class SeatPortTests(unittest.TestCase):
    def _ini(self, text):
        root = tempfile.mkdtemp(prefix="agdx-server-ini-")
        self.addCleanup(__import__("shutil").rmtree, root, True)
        path = os.path.join(root, "mkdxhook.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_section_port(self):
        path = self._ini("[Banapass]\nEnabled = 1\nServerPort = 9301\n")
        self.assertEqual(server.seat_port(path), 9301)

    def test_default_port_when_section_has_no_port(self):
        path = self._ini("[Banapass]\nEnabled = 1\n")
        self.assertEqual(server.seat_port(path), 9201)

    def test_absent_section_is_not_served(self):
        path = self._ini("[Options]\nOnlineMatching = 1\n")
        self.assertEqual(server.seat_port(path), 0)

    def test_disabled_is_not_served(self):
        path = self._ini("[Banapass]\nEnabled = 0\nServerPort = 9301\n")
        self.assertEqual(server.seat_port(path), 0)

    def test_malformed_port_is_not_served(self):
        path = self._ini("[Banapass]\nServerPort = not-a-port\n")
        self.assertEqual(server.seat_port(path), 0)

    def test_missing_file_is_not_served(self):
        self.assertEqual(server.seat_port("/nonexistent/mkdxhook.ini"), 0)


if __name__ == "__main__":
    unittest.main()
