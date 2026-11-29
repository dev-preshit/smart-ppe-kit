"""Tests for the hardware-free parts of tools/s7_bench.py (argument rules, log slicing). No serial port, no hub."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import s7_bench as sb  # noqa: E402


class TextAfter(unittest.TestCase):
    def test_segments_between_recorder_resets(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "x.log")
        with open(p, "w", encoding="utf-8") as f:
            f.write("# h\n2026 | E 1 0 1\n2026 | TX RESET\n2026 | E 5 0 1\n2026 | TX RESET\n2026 | E 9 0 0\n")
        self.assertIn("E 5 0 1", sb.text_after(p, 1))
        self.assertNotIn("E 1 0 1", sb.text_after(p, 1))
        self.assertNotIn("E 9 0 0", sb.text_after(p, 1))
        self.assertEqual(sb.text_after(p, 2).strip(), "2026 | E 9 0 0")
        self.assertEqual(sb.text_after(p, 5), "")


class Args(unittest.TestCase):
    def test_tc52_needs_outage_and_events(self):
        with self.assertRaises(SystemExit):
            sb.main(["tc52", "--hub", "COM3", "--inj", "COM8", "--events", "60"])
        with self.assertRaises(SystemExit):
            sb.main(["tc52", "--hub", "COM3", "--inj", "COM8", "--outage", "wifi", "--events", "60"])

    def test_injector_runs_need_inj(self):
        for cmd in ("tc50", "tc76", "tc46rel-pkt"):
            with self.assertRaises(SystemExit):
                sb.main([cmd, "--hub", "COM3"])

    def test_flags(self):
        self.assertEqual((sb.FLAG_HB, sb.FLAG_EV, sb.FLAG_EV_BOOT), (0x40, 0x60, 0x70))   # spec 3.1, version 1


if __name__ == "__main__":
    unittest.main()
