"""Tests for tools/soak_monitor.py (SC-11). Synthetic logs only, no hardware."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import soak_monitor as sm  # noqa: E402


def serial(lines):
    d = tempfile.mkdtemp()
    p = os.path.join(d, "s.log")
    with open(p, "w", encoding="utf-8") as f:
        f.write("# tc=TC-77\n")
        for t, l in lines:
            f.write("2026-11-29T%s | %s\n" % (t, l))
    return p


BASE = [("10:00:00.000", "BOOT reset_reason=1"), ("10:01:00.000", "HEAP free=200000 min=190000 t_ms=60000"),
        ("11:00:00.000", "HEAP free=199500 min=189000 t_ms=3600000"), ("14:00:01.000", "HEAP free=199000 min=189000 t_ms=14400000")]


class Soak(unittest.TestCase):
    def test_clean_run_passes(self):
        self.assertEqual(sm.main(["--serial", serial(BASE), "--hours", "4"]), 0)

    def test_unplanned_reset_fails_planned_does_not(self):
        p = serial(BASE + [("12:00:00.000", "BOOT reset_reason=6")])
        self.assertEqual(sm.main(["--serial", p]), 1)
        r = sm.analyze_serial(p)
        self.assertEqual(r["hub_resets"], [{"t_s": 7200.0, "reset_reason": 6, "planned": False}])
        p = serial(BASE + [("11:59:50.000", "OK prov restart, restarting"), ("12:00:00.000", "BOOT reset_reason=3")])
        self.assertEqual(sm.main(["--serial", p]), 0)

    def test_heap_drop_over_1pct_fails(self):
        p = serial(BASE + [("13:00:00.000", "HEAP free=197000 min=187150 t_ms=1")])   # 1.5 % below the first low-water mark 190000
        self.assertEqual(sm.main(["--serial", p]), 1)
        self.assertAlmostEqual(sm.analyze_serial(p)["heap"]["drop_pct"], 1.5)

    def test_node_reboots_against_planned(self):
        p = serial(BASE + [("12:00:00.000", "MSG msg_type=NODE_REBOOT vest_id=1 node_id=2 state=WORN missed=63 t_ms=5 hub_seq=9")])
        self.assertEqual(sm.main(["--serial", p]), 1)
        self.assertEqual(sm.main(["--serial", p, "--planned-node-reboots", "1"]), 0)

    def test_too_short(self):
        self.assertEqual(sm.main(["--serial", serial(BASE), "--hours", "5"]), 1)

    def test_status_intervals_use_generation_time(self):
        d = tempfile.mkdtemp()
        g = os.path.join(d, "g.jsonl")
        with open(g, "w") as f:
            for i, (mono, age) in enumerate([(60000, 0), (121500, 1500), (180200, 0)]):
                f.write(json.dumps({"mono_ms": mono, "epoch": 1, "stored": True, "hub_seq": i,
                                    "msg": {"msg_type": "HUB_STATUS", "hub_seq": i, "age_ms": age}}) + "\n")
        n, iv = sm.status_intervals(g)
        self.assertEqual(n, 3)
        self.assertEqual(iv, [60.0, 60.2])


if __name__ == "__main__":
    unittest.main()
