"""Tests for the hardware-free parts of tools/s9_bench.py (S9 wording, node FW identity check). No serial port."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import s9_bench as s9  # noqa: E402

HEAD = (0x1234ABCD, 0x0BADF00D, 0)
GOOD = "FW common=1234abcd node=0badf00d dirty=0 type=0 hooks=1"


class Wording(unittest.TestCase):
    def test_full_count_header_says_reduced(self):
        t = s9.s9_text("smoke: 100 events on 1 node (S9 runs the full TC-71)")
        self.assertIn("reduced count, deadline: 100 events on 1 node instead of 100 per node x 5", t)
        self.assertNotIn("smoke", t)

    def test_lower_count_keeps_its_number(self):
        t = s9.s9_text("reduced count, deadline: 40 events on 1 node instead of 100 per node")
        self.assertIn("deadline: 40 events on 1 node instead of 100 per node x 5", t)

    def test_plan_and_verdict(self):
        self.assertIn("(TC-71 S9, reduced count)", s9.s9_text("pass >= 99 % (smoke; full TC-71 in S9)"))
        self.assertTrue(s9.s9_text("TC-71 smoke 100/100 events").startswith("TC-71 S9 (reduced count) 100/100"))

    def test_other_text_unchanged(self):
        self.assertEqual(s9.s9_text("STEP node counter at start 5"), "STEP node counter at start 5")


class NodeFw(unittest.TestCase):
    def test_head_foot_hook_build_ok(self):
        self.assertIsNone(s9.node_fw_problem("12:00 | " + GOOD, HEAD))

    def test_refusals(self):
        self.assertIn("no FW line", s9.node_fw_problem(None, HEAD))
        self.assertIn("uncommitted", s9.node_fw_problem(GOOD, HEAD[:2] + (1,)))
        self.assertIn("HEAD is", s9.node_fw_problem(GOOD.replace("0badf00d", "0badf00e"), HEAD))
        self.assertIn("dirty tree", s9.node_fw_problem(GOOD.replace("dirty=0", "dirty=1"), HEAD))
        self.assertIn("FOOT", s9.node_fw_problem(GOOD.replace("type=0", "type=1"), HEAD))
        self.assertIn("release build", s9.node_fw_problem(GOOD.replace("hooks=1", "hooks=0"), HEAD))


class Args(unittest.TestCase):
    def test_tc71_needs_hub_and_node_port(self):
        with self.assertRaises(SystemExit):
            s9.main(["tc71", "--hub", "COM3"])
        with self.assertRaises(SystemExit):
            s9.main(["tc71", "--node-port", "COM9"])

    def test_parse_error_leaves_s7_module_alone(self):
        with self.assertRaises(SystemExit):
            s9.main(["tc71"])
        self.assertEqual(s9.s7_bench.SPRINT, "S7")


if __name__ == "__main__":
    unittest.main()
