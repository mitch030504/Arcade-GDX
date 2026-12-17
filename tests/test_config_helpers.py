"""Host tests for the settings-window/input pure helpers (no hardware)."""
import os
import sys
import unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from agdx import config
except Exception as exc:  # PySide6 is optional for the release CI unit step
    config = None
    _IMPORT_ERROR = exc


@unittest.skipIf(config is None, "PySide6 not installed")
class TestConfigHelpers(unittest.TestCase):
    def test_capture_binding_for_endpoint_pedal_uses_rest_aware_binding(self):
        f = config.binding_for_joystick_axis
        self.assertEqual(f(0, 1, -1.0, 1.0), "JOY0:A2~")
        self.assertEqual(f(0, 1, 1.0, -1.0), "JOY0:A2~")
        self.assertEqual(f(0, 0, 0.0, 0.8, "steer"), "JOY0:A1")
        self.assertEqual(f(0, 0, 0.0, -0.8, "steer"), "JOY0:A1!")

    def test_capture_binding_for_centred_or_combined_pedal_keeps_direction(self):
        f = config.binding_for_joystick_axis
        self.assertEqual(f(0, 1, 0.0, 1.0), "JOY0:A2~+")
        self.assertEqual(f(0, 1, 0.0, -1.0), "JOY0:A2~-")
        self.assertEqual(f(0, 2, 0.033, 0.9), "JOY0:A3~+")
        self.assertEqual(f(0, 2, 0.5, -0.2), "JOY0:A3~-")

    def test_pedal_travel_rest_offset(self):
        t = config.pedal_travel
        self.assertAlmostEqual(t(0.033, 0.033), 0.0)
        self.assertAlmostEqual(t(1.0, 0.033), 1.0)
        self.assertAlmostEqual(t(-0.5, 1.0), 0.75)
        self.assertAlmostEqual(t(0.5, -1.0), 0.75)
        self.assertAlmostEqual(t(0.5, 0.0, 1), 0.5)
        self.assertAlmostEqual(t(-0.5, 0.0, 1), 0.0)
        self.assertAlmostEqual(t(-0.5, 0.0, -1), 0.5)

    def test_input_state_live_preview_rest_and_direction(self):
        st = config.InputState()
        st.update({"joys": [{"i": 0, "axes": [0.0, 0.033, -1.0, 0, 0, 0], "b": 0, "pov": -1}]})
        self.assertEqual(st.eval("JOY0:A2~+", 12), (0.0, None))
        st.update({"joys": [{"i": 0, "axes": [0.0, 0.6, -1.0, 0, 0, 0], "b": 0, "pov": -1}]})
        val, full = st.eval("JOY0:A2~+", 12)
        self.assertGreater(val, 0.5)
        self.assertIsNone(full)
        # endpoint rest: rest gives 0, far end gives 1
        st2 = config.InputState()
        st2.update({"joys": [{"i": 0, "axes": [0, -1.0, 1.0, 0, 0, 0], "b": 0, "pov": -1}]})
        self.assertEqual(st2.eval("JOY0:A2~", 12)[0], 0.0)

    def test_pedal_sensitivity_clamps_to_the_tp_scale(self):
        f = config.pedal_sensitivity
        # Boundaries and the TP default.
        self.assertEqual(f(1), 1)
        self.assertEqual(f(10), 10)
        self.assertEqual(f(255), 255)
        # Out of range clamps to the nearest end.
        self.assertEqual(f(0), 1)
        self.assertEqual(f(-4), 1)
        self.assertEqual(f(256), 255)
        self.assertEqual(f(9999), 255)
        # Junk falls back to instant (255), like the hook's INI parser.
        self.assertEqual(f("junk"), 255)
        self.assertEqual(f(""), 255)
        self.assertEqual(f(None), 255)
        # Numeric strings and whitespace parse.
        self.assertEqual(f(" 42 "), 42)

    def test_steer_sensitivity_clamps_to_the_tp_scale(self):
        f = config.steer_sensitivity
        # Boundaries and the TP default.
        self.assertEqual(f(1), 1)
        self.assertEqual(f(10), 10)
        self.assertEqual(f(127), 127)
        # Out of range clamps to the nearest end.
        self.assertEqual(f(0), 1)
        self.assertEqual(f(-4), 1)
        self.assertEqual(f(128), 127)
        self.assertEqual(f(9999), 127)
        # Junk falls back to the TP default (10), like the hook's INI parser.
        self.assertEqual(f("junk"), 10)
        self.assertEqual(f(""), 10)
        self.assertEqual(f(None), 10)
        # Numeric strings and whitespace parse.
        self.assertEqual(f(" 42 "), 42)

    def test_full_axis_deadzone_is_continuous(self):
        st = config.InputState()
        st.update({"pads": [{"i": 0, "b": 0, "lx": 0.121, "ly": 0, "rx": 0, "ry": 0, "lt": 0, "rt": 0}]})
        _, full = st.eval("PAD:LX", 12)
        self.assertIsNotNone(full)
        self.assertLess(abs(full), 0.01)

    def test_device_parts_dedupes_generic_winmm_twin(self):
        pads = {0: {"i": 0}}
        joys = {0: {"i": 0, "name": "Wine joystick driver", "na": 5, "nb": 10, "mid": 0x28de, "pid": 0x1304},
                1: {"i": 1, "name": "Wine joystick driver", "na": 4, "nb": 13, "mid": 0x044f, "pid": 0xb677}}
        parts = config.device_parts(pads, joys)
        self.assertEqual(len(parts), 2)
        self.assertIn("Controller 1", parts[0])
        self.assertIn("044f:b677", parts[1])


if __name__ == "__main__":
    unittest.main()
