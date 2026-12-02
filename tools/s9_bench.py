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
    s = re.sub(r"reduced count, deadline: (\d+) events on 1 node instead of 100 per node(?! x 5)", TC71_SCOPE, s)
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
    lines = read_node_show(port, wait_s)
    return next((ln for ln in lines if FW_RE.search(ln)), None) if lines else None


def read_node_show(port, wait_s=150.0, sleep_after=False):
    """All lines of the node's 'show' answer (CFG, FW, STATE, NODE ...), [] if the port never appeared.
    sleep_after: send 'sleep on' afterwards (TC-70 runs the node with its real sleep)."""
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
                return []
            time.sleep(0.3)
    out = []
    try:
        ser.write(b"sleep off\n")
        time.sleep(1.0)
        ser.reset_input_buffer()
        ser.write(b"show\n")
        t = time.time() + 3.0
        while time.time() < t:
            ln = ser.readline().decode("utf-8", errors="replace").strip()
            if ln:
                out.append(ln)
        if sleep_after:
            ser.write(b"sleep on\n")
            time.sleep(0.3)
        return out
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


# ---------------------------------------------------------------- TC-70 alert latency (DECISIONS 2026-12-01 S9 report 1)
# Method B (approved): remove time = the PC prompt "REMOVE NOW" (a recorder SYNC is sent at the same moment, so prompt and
# motor edge are on the recorder's clock); motor ON = first rising edge on recorder ch0 (GPIO 4 <- hub GPIO 5). Owner removes
# AFTER the prompt, so the measured latency is >= the real one (reaction error ~1 s, not measured).
TC70_TYPES = {"foot": ("TC-70a", 0, "boot (FSR)"), "glove": ("TC-70b", 1, "glove"), "helmet": ("TC-70c", 2, "helmet")}
RE_REC_EDGE = re.compile(r"(?:^|\| )E (\d+) ([01]) ([01])\s*$")
RE_SYNC = re.compile(r"(?:^|\| )SYNC (\d+)\s*$")
RE_CFG = re.compile(r"CFG type=(\d+) settle_ms=(\d+) grace_s=(\d+)")
WORN, NOT_WORN = 1, 0                                           # wire values (ppe_proto.h)
HUB_HB_TEST = 3600                                              # empty slots 2-5 stay UNKNOWN for ~2 h (report 1 P1)


def wrap32(later, earlier):
    return (later - earlier) & 0xFFFFFFFF


def rec_edges(lines):
    """(t_us, ch, lvl) of every recorder edge line, in order."""
    out = []
    for ln in lines:
        m = RE_REC_EDGE.search(ln)
        if m:
            out.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    return out


def first_motor_on(lines, sync_us):
    """Seconds from the SYNC (prompt) to the first motor ON edge (ch0 rising) after it, None if none.
    32-bit wrap safe for runs shorter than ~35 min after the sync."""
    for t, ch, lvl in rec_edges(lines):
        if ch == 0 and lvl == 1 and wrap32(t, sync_us) < 0x80000000:
            return wrap32(t, sync_us) / 1e6
    return None


def node_cfg_problem(lines, node_type):
    """None if the node's CFG line is grace 25 s, settle 0 ms, of the run's type; else the reason."""
    m = next((RE_CFG.search(ln) for ln in lines if RE_CFG.search(ln)), None)
    if not m:
        return "no CFG line from the node ('show')"
    typ, settle, grace = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if typ != node_type:
        return "node CFG type %d, the run needs type %d" % (typ, node_type)
    if grace != 25 or settle != 0:
        return "node grace_s=%d settle_ms=%d; TC-70 runs the defaults grace 25 s, settle 0 ms (limit 28 s): re-provision" % (grace, settle)
    return None


def judge_tc70(lat, trials, limit):
    """(verdict, text). Every planned trial must have a motor ON edge within the limit."""
    got = [x for x in lat if x is not None]
    if len(lat) < trials or len(got) < len(lat):
        return "FAIL", "%d of %d trials with a motor ON edge (%s)" % (len(got), trials, fmt_lat(lat))
    worst = max(got)
    ok = worst <= limit
    return ("PASS" if ok else "FAIL"), "%d/%d trials, max %.2f s (limit %.1f s): %s" % (
        sum(1 for x in got if x <= limit), trials, worst, limit, fmt_lat(lat))


def fmt_lat(lat):
    return ", ".join("none" if x is None else "%.2f" % x for x in lat)


def beep(n=1):
    try:
        import winsound
        for _ in range(n):
            winsound.Beep(1200, 250)
    except Exception:
        print("\a", end="", flush=True)


def big(r, text, n_beep=0):
    """Owner prompt: large on the console, one PROMPT line in the log."""
    print("\n" + "=" * 70 + "\n   " + text + "\n" + "=" * 70, flush=True)
    r.note("PROMPT " + text)
    if n_beep:
        beep(n_beep)


class NodeLog:
    """Background node serial capture for TC-70 (DECISIONS 2026-12-02 S9 report 2 Q1): the node's USB port exists only
    while it is awake, so the port is re-opened (DTR/RTS low, never a reset) whenever it appears; every line is written with
    the PC time; NODEPORT open/closed lines mark the gaps. The node prints its buffered marks (WAKE, CAND, GRACE_START ...)
    while awake."""

    def __init__(self, port, path):
        import threading
        self.port, self.path, self.stop_flag = port, path, False
        self.f = open(path, "x", encoding="utf-8", newline="\n")   # never appends (RULES 5)
        self.f.write("# node capture %s (re-opened whenever the port appears; PC time | line)\n" % port)
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _w(self, text):
        self.f.write("%s | %s\n" % (s7_bench.logger.now_iso(), text))
        self.f.flush()

    def _run(self):
        import serial
        while not self.stop_flag:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = self.port, 115200, 0.2
            ser.dtr = False
            ser.rts = False
            try:
                ser.open()
            except Exception:
                time.sleep(0.2)
                continue
            self._w("NODEPORT open")
            try:
                while not self.stop_flag:
                    ln = ser.readline().decode("utf-8", errors="replace").strip()
                    if ln:
                        self._w(ln)
            except Exception:
                pass
            try:
                ser.close()
            except Exception:
                pass
            self._w("NODEPORT closed (node asleep or restarting)")

    def close(self):
        self.stop_flag = True
        self.t.join(3)
        self.f.close()


def cmd_tc70(a):
    import node_build
    import inject as inj
    tc, ntype, label = TC70_TYPES[a.type]
    show = read_node_show(a.node_port, sleep_after=True)
    fw = next((ln for ln in show if FW_RE.search(ln)), None)
    prob = node_fw_problem(fw, node_build.fw_identity(), node_type=ntype) or node_cfg_problem(show, ntype)
    if prob:
        print("ERROR: node: %s. Nothing was logged." % prob)
        return 2
    print("node ok: %s" % fw)
    limit = 25 + 0 + 3.0
    r = S9Run(a, tc, [
        "plan: TC-70 %s node %s (node 1, %s hook build, real sleep, grace 25 s, settle 0 ms), %d remove trials by hand; "
        "remove time = PC prompt REMOVE NOW (recorder SYNC at the prompt); motor ON = first rising edge on recorder ch0 "
        "(%s GPIO 4 <- hub GPIO 5); limit GRACE_S + SETTLE_MS + 3 s = %.0f s (NFR-01)" % (label, a.node_port, a.type, a.trials, a.rec, limit),
        "method: DECISIONS 2026-12-01 S9 report 1 Q1 B (no logic analyzer on the contact input; owner removes after the prompt, "
        "measured >= real latency, reaction error about 1 s not measured)",
        "reduced count, deadline: %d trials per node type instead of 30 (DECISIONS 2026-11-30 fast-track cut list)" % a.trials,
        "setup: hub hook 'set heartbeat %d' so the empty slots 2-5 do not go OFFLINE and hold the alert (report 1 P1)" % HUB_HB_TEST,
        "node: " + fw])
    rec = None
    nlog = None
    lat = []
    try:
        if a.node_log:
            nlog = NodeLog(a.node_port, r.path[:-4] + ".node.log")
            r.note("STEP node serial capture on %s -> %s" % (a.node_port, os.path.basename(nlog.path)))
        # hub: fresh boot (all slots UNKNOWN; slots already OFFLINE stay OFFLINE otherwise), long offline timeout, check it
        m_boot = r.mark()
        r.fresh_boot()
        # the hub has restarted by itself (POWERON) 2.5-5.6 s after the RTS reset in 3 sessions (A-163, A-169): wait it out
        extra = 0
        t_end = time.time() + 10
        while time.time() < t_end:
            n_boot = sum(1 for ln in r.cap.lines[m_boot:] if "msg_type=HUB_BOOT" in ln)
            if n_boot > 1 + extra:
                extra = n_boot - 1
                r.note("STEP the hub restarted by itself after the reset (%d extra HUB_BOOT): waiting for Wi-Fi again" % extra)
                m_w = max(i for i, ln in enumerate(r.cap.lines) if "msg_type=HUB_BOOT" in ln)
                if r.wait_line(r"^WIFI connected", m_w, 60)[0] is None:
                    raise s7_bench.Fail("setup: Wi-Fi did not connect after the extra hub restart")
                t_end = time.time() + 10                     # watch another 10 s after each extra restart
            time.sleep(0.2)
        r.note("CHECK hub stable 10 s after the reset (extra restarts: %d)" % extra)
        boots_before_trials = sum(1 for ln in r.cap.lines if "msg_type=HUB_BOOT" in ln)
        r.cap.send("set heartbeat %d" % HUB_HB_TEST)
        time.sleep(0.5)
        m = r.mark()
        r.cap.send("dump")
        if r.wait_line(r"^DUMP end", m, 6)[0] is None:
            raise s7_bench.Fail("setup: no dump from the hub")
        line, _ = r.wait_line(r"^DUMP hub .*offline_timeout_s=(\d+)", m, 0.1)
        mt = re.search(r"offline_timeout_s=(\d+)", line or "")
        if not mt or int(mt.group(1)) < 2 * HUB_HB_TEST:
            raise s7_bench.Fail("setup: hub offline_timeout_s is %s after 'set heartbeat %d'" % (mt.group(1) if mt else "unknown", HUB_HB_TEST))
        r.note("CHECK hub offline_timeout_s=%s (>= %d): ok" % (mt.group(1), 2 * HUB_HB_TEST))
        st = re.search(r"^DUMP node=1 state=(\w+) last_counter=(\d+)", "\n".join(r.cap.lines[m:]), re.M)
        n2 = re.search(r"^DUMP node=2 state=\w+ last_counter=(\d+)", "\n".join(r.cap.lines[m:]), re.M)
        node1_state = st.group(1) if st else "UNKNOWN"
        # recorder
        rec = s7_bench.logger.Capture(a.rec, 115200, r.path[:-4] + ".rec.log", ["recorder capture for %s" % os.path.basename(r.path)])
        time.sleep(0.5)
        rec.send("RESET")
        if not rec.wait_for(lambda l: l.strip() == "READY", 3):
            raise s7_bench.Fail("setup: the recorder on %s does not answer RESET" % a.rec)
        # wire check: injected node 2 NOT_WORN must give motor ON edges on ch0, then node 2 WORN
        if not n2:
            raise s7_bench.Fail("setup: no node 2 line in the hub dump")
        c2 = int(n2.group(1)) + 1000
        ready = max(i for i, l in enumerate(rec.lines) if l.strip() == "READY")
        time.sleep(2.0)
        quiet = [e for e in rec_edges(rec.lines[ready + 1:]) if e[1] == 0 and e[2] == 1]
        n1 = [int(mm.group(1)) for mm in (re.search(r"^ACC .*\bnode=1 .*state=(\d)\b", ln) for ln in r.cap.lines[m_boot:]) if mm]
        n1_nw = bool(n1) and n1[-1] == NOT_WORN          # e.g. the node's boot event after an owner RESET: a correct alert
        r.note("CHECK motor quiet after the hub boot (slots 2-5 UNKNOWN): %d ON edges: %s" % (
            len(quiet), "ok" if not quiet else ("expected: node 1 reported NOT_WORN" if n1_nw else "FAIL")))
        if quiet and not n1_nw:
            raise s7_bench.Fail("setup: the motor runs after the hub boot with every node UNKNOWN")
        n0 = len(rec.lines)
        m = r.mark()
        r.cap.send("inject " + inj.signed(2, c2, NOT_WORN).hex())
        time.sleep(3.0)
        acc_nw = r.wait_line(r"^ACC .*\bnode=2 ctr=%d state=%d\b" % (c2, NOT_WORN), m, 0.1)[0]
        ons = [e for e in rec_edges(rec.lines[n0:]) if e[1] == 0 and e[2] == 1]
        m = r.mark()
        r.cap.send("inject " + inj.signed(2, c2 + 1, WORN).hex())
        acc_w = r.wait_line(r"^ACC .*\bnode=2 ctr=%d state=%d\b" % (c2 + 1, WORN), m, 3)[0]
        r.note("CHECK wire: injected node 2 NOT_WORN accepted=%s, %d motor ON edges on recorder ch0 in 3 s (want >= 2); node 2 WORN "
               "accepted=%s: %s" % (bool(acc_nw), len(ons), bool(acc_w), "ok" if acc_nw and acc_w and len(ons) >= 2 else "FAIL"))
        if not (acc_nw and acc_w):
            raise s7_bench.Fail("setup: the hub did not accept the injected node 2 packets")
        if len(ons) < 2:
            raise s7_bench.Fail("setup: no motor edges on the recorder: check the wire recorder GPIO 4 <- hub GPIO 5 and GND")
        big(r, "SETUP OK. TC-70 %s: %d trials start now. Watch this window." % (label.upper(), a.trials), 1)
        time.sleep(3)
        n1 = [int(mm.group(1)) for mm in (re.search(r"^ACC .*\bnode=1 .*state=(\d)\b", ln) for ln in r.cap.lines[m_boot:]) if mm]
        if n1:
            node1_state = "WORN" if n1[-1] == WORN else "NOT_WORN"
        if node1_state == "WORN":
            # start from NOT_WORN: a WORN left over (pad already empty) would send its NOT_WORN inside trial 1
            m = r.mark()
            big(r, "BEFORE TRIAL 1: take it OFF now (%s) and leave it off" % a.remove_text, 2)
            if r.wait_line(r"^ACC .*\bnode=1 .*state=%d\b" % NOT_WORN, m, 60)[0] is None:
                raise s7_bench.Fail("setup: node 1 did not report NOT_WORN within 60 s before trial 1")
            r.note("STEP node 1 NOT_WORN before trial 1")
        for i in range(1, a.trials + 1):
            # 1. worn, motor off
            if True:
                m = r.mark()
                big(r, "TRIAL %d of %d: PUT ON now (%s) and keep it on" % (i, a.trials, a.wear_text), 2)
                line, _ = r.wait_line(r"^ACC .*\bnode=1 .*state=%d\b" % WORN, m, 60)
                if line is None:
                    raise s7_bench.Fail("trial %d: no WORN packet of node 1 within 60 s after PUT ON" % i)
                r.note("STEP trial %d: hub accepted WORN" % i)
            quiet_from = time.time()
            end = time.time() + 20
            k = len(rec.lines)
            while time.time() - quiet_from < 3.0:
                if any(e[1] == 0 and e[2] == 1 for e in rec_edges(rec.lines[k:])):
                    quiet_from, k = time.time(), len(rec.lines)
                if time.time() > end:
                    raise s7_bench.Fail("trial %d: the motor does not stop after WORN (another node in alert?)" % i)
                time.sleep(0.1)
            r.note("STEP trial %d: motor off for 3 s" % i)
            print("   keep it ON, wait ...", flush=True)
            time.sleep(a.hold)
            # 2. countdown, REMOVE NOW + SYNC
            for c in (3, 2, 1):
                print("   remove in %d ..." % c, flush=True)
                time.sleep(1.0)
            m = r.mark()
            k = len(rec.lines)
            big(r, "TRIAL %d of %d: REMOVE NOW (%s)" % (i, a.trials, a.remove_text))
            rec.send("SYNC")
            beep(1)
            sync_us = None
            t_end = time.time() + 3
            while sync_us is None and time.time() < t_end:
                for ln in rec.lines[k:]:
                    ms = RE_SYNC.search(ln)
                    if ms:
                        sync_us = int(ms.group(1))
                time.sleep(0.02)
            if sync_us is None:
                raise s7_bench.Fail("trial %d: the recorder did not answer SYNC" % i)
            # 3. wait for the motor
            x = None
            t_end = time.time() + limit + 15
            while x is None and time.time() < t_end:
                x = first_motor_on(rec.lines[k:], sync_us)
                time.sleep(0.1)
            acc, _ = r.wait_line(r"^ACC .*\bnode=1 .*state=%d\b" % NOT_WORN, m, 0.1)
            if sum(1 for ln in r.cap.lines if "msg_type=HUB_BOOT" in ln) > boots_before_trials:
                raise s7_bench.Fail("trial %d: the hub restarted during the trial (POWERON); the trial is not judged" % i)
            lat.append(x)
            r.note("TRIAL %d latency_s=%s (sync_us=%d) hub NOT_WORN ACC %s: %s" % (
                i, "none" if x is None else "%.3f" % x, sync_us, "seen" if acc else "NOT seen",
                "ok" if x is not None and x <= limit else "OVER LIMIT"))
            print("   trial %d: %s" % (i, "no motor start" if x is None else "motor started %.1f s after the prompt" % x), flush=True)
        big(r, "ALL %d TRIALS DONE. Put it back ON and leave it. Tell Claude 'done'." % a.trials, 3)
        v, text = judge_tc70(lat, a.trials, limit)
        r.note("RESULT tc70 type=%s trials=%d latencies_s=[%s] limit_s=%.1f" % (a.type, a.trials, fmt_lat(lat), limit))
        return r.close(v, "TC-70 %s: %s" % (label, text))
    except s7_bench.Fail as e:
        big(r, "STOPPED: %s. Tell Claude." % e, 3)
        r.note("RESULT tc70 type=%s partial latencies_s=[%s]" % (a.type, fmt_lat(lat)))
        return r.close("FAIL" if lat else "BLOCKED", str(e))
    finally:
        if rec:
            rec.close()
        if nlog:
            nlog.close()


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
    p = sub.add_parser("tc70")
    p.add_argument("--type", required=True, choices=sorted(TC70_TYPES)); p.add_argument("--hub", required=True)
    p.add_argument("--rec", required=True); p.add_argument("--node-port", required=True)
    p.add_argument("--trials", type=int, default=5); p.add_argument("--hold", type=float, default=8.0, help="s worn before the countdown")
    p.add_argument("--wear-text", default="close the contact"); p.add_argument("--remove-text", default="open the contact")
    p.add_argument("--node-log", action="store_true", help="capture the node serial (re-opened whenever the port appears)")
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.set_defaults(fn=cmd_tc70)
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
