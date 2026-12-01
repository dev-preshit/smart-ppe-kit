#!/usr/bin/env python3
"""S9 bench driver (integration). TEST TOOL, public Appendix A test key only.

Thin wrapper around tools/s7_bench.py: the same tested code paths, with S9 logs (test_logs/S9/<TC>_<sha7>.log),
S9 summary rows (test_logs/summary_s9.csv) and the S9 scope text in the log header.

  TC-71 (DECISIONS 2026-11-30 fast-track cut list): 100 scripted events on 1 node instead of 100 per node x 5.
  A real FOOT node with test hooks changes state by the 'adc' hook; the hub must have an ACC line for each event.
  Before the hub log is opened, the node's FW line ('show') must be HEAD's node build (RULES 4; s7_bench tc71
  checked only the hub).

  py tools/s9_bench.py tc71 --hub COM3 --node-port COM9 --token-file C:\\keys\\gw_token.txt     # ~14 min, unattended
  py tools/s9_bench.py result --tc TC-71 --result PASS                                          # one summary_s9.csv row
Add --rehearsal for a trial (log under test_logs/scratch, "not evidence").
"""
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import s7_bench  # noqa: E402

SPRINT = "S9"
TC71_SCOPE = ("reduced count, deadline: \\1 events on 1 node instead of 100 per node x 5 "
              "(DECISIONS 2026-11-30 fast-track cut list)")
FW_RE = re.compile(r"FW common=([0-9a-f]{8}) node=([0-9a-f]{8}) dirty=(\d) type=(\d) hooks=(\d)")
FOOT = 0


def s9_text(s):
    """S7 wording of the TC-71 smoke -> S9 wording (header and verdict lines only)."""
    s = re.sub(r"smoke: (\d+) events on 1 node \(S9 runs the full TC-71\)", TC71_SCOPE, s)
    s = re.sub(r"reduced count, deadline: (\d+) events on 1 node instead of 100 per node", TC71_SCOPE, s)
    s = s.replace("(smoke; full TC-71 in S9)", "(TC-71 S9, reduced count)")
    s = s.replace("TC-71 smoke ", "TC-71 S9 (reduced count) ")
    return s


class S9Run(s7_bench.Run):
    def __init__(self, a, tc, extra=(), release=False, stub=True):
        super().__init__(a, tc, [s9_text(x) for x in extra], release=release, stub=stub)

    def close(self, verdict, text):
        return super().close(verdict, s9_text(text))


def node_fw_problem(line, expected, node_type=FOOT):
    """None if the node's FW line is HEAD's hook build of this type, else the reason."""
    m = FW_RE.search(line or "")
    if not m:
        return "no FW line from the node ('show')"
    common, node, dirty, typ, hooks = int(m.group(1), 16), int(m.group(2), 16), int(m.group(3)), int(m.group(4)), int(m.group(5))
    if expected[2]:
        return "common/ or firmware/node_sense has uncommitted changes: commit first, the identity must name HEAD"
    if (common, node) != tuple(expected[:2]):
        return "the node runs common=%08x node=%08x but HEAD is common=%08x node=%08x" % (common, node, expected[0], expected[1])
    if dirty:
        return "the node firmware was built from a dirty tree"
    if typ != node_type:
        return "the node is type %d, the run needs type %d (FOOT)" % (typ, node_type)
    if hooks != 1:
        return "the node is a release build (hooks=0); the run needs the test hooks"
    return None


def read_node_fw(port, wait_s=150.0):
    """Open the node port (DTR/RTS low), keep the node awake ('sleep off'), return its FW line from 'show'.
    A sleeping node has no USB port: wait for a wake (heartbeat) up to wait_s."""
    import serial
    end = time.time() + wait_s
    ser = None
    while ser is None:
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = port, 115200, 0.2
            ser.dtr = False
            ser.rts = False
            ser.open()
        except Exception:
            ser = None
            if time.time() > end:
                return None
            time.sleep(0.3)
    try:
        ser.write(b"sleep off\n")
        time.sleep(1.0)
        ser.reset_input_buffer()
        ser.write(b"show\n")
        t = time.time() + 4.0
        while time.time() < t:
            ln = ser.readline().decode("utf-8", errors="replace")
            if FW_RE.search(ln):
                return ln.strip()
        return None
    finally:
        ser.close()


def cmd_tc71(a):
    import node_build
    line = read_node_fw(a.node_port)
    prob = node_fw_problem(line, node_build.fw_identity())
    if prob:
        print("ERROR: node firmware identity: %s. Nothing was logged." % prob)
        return 2
    print("node firmware identity ok: %s" % line)
    return s7_bench.cmd_tc71(a)


def use_s9():
    s7_bench.SPRINT = SPRINT            # log_path and summary rows follow the module global
    s7_bench.Run = S9Run                # cmd_tc71 builds its Run through the module global


def main(argv=None):
    ap =s7_bench.argparse.ArgumentParser(description=__doc__, formatter_class=s7_bench.argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tc71")
    p.add_argument("--tc", default="TC-71"); p.add_argument("--hub", required=True); p.add_argument("--node-port", required=True)
    p.add_argument("--node", type=int, default=1); p.add_argument("--events", type=int, default=100)
    p.add_argument("--period", type=float, default=8.0, help="s per event (node grace must be shorter)")
    p.add_argument("--leave-awake", action="store_true", help="do not send 'sleep on' at the end")
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.set_defaults(fn=cmd_tc71)
    p = sub.add_parser("result")
    p.add_argument("--tc", required=True); p.add_argument("--result", required=True, choices=("PASS", "FAIL", "BLOCKED", "INCOMPLETE"))
    p.add_argument("--sha", help="sha7 of the run (default HEAD)"); p.add_argument("--note")
    p.set_defaults(fn=s7_bench.cmd_result)
    a = ap.parse_args(argv)
    use_s9()
    try:
        return a.fn(a)
    except s7_bench.Fail as e:
        print("ERROR:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
