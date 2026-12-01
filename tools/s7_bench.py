#!/usr/bin/env python3
"""S7 uplink bench driver (TC-50, TC-52, TC-54, TC-76; 'check' = setup check). TEST TOOL, public Appendix A test key only.

One process runs the gateway stub (tools/gateway_stub.py, in a thread), captures the hub serial port
(tools/logger.py format) and drives the injector C3 (tools/injector, on air, 5 copies 500 ms apart). Stub arrival times
and injector send times come from the same PC monotonic clock (TC-76).
Logs: test_logs/S7/<TC>_<sha7>.log (hub serial + driver notes) and test_logs/S7/<TC>_<sha7>.gw.jsonl (stub).
The hub must run the bench build of HEAD (FW line checked before any log is opened, RULES 4), be provisioned with the
test key, the Wi-Fi network, gw = this PC's LAN IP and --port, and the same token as --token-file (tools/provision.py).

  py tools/s7_bench.py check --hub COM3 --token-file C:\\keys\\gw_token.txt          # Wi-Fi + firewall + token, not evidence
  py tools/s7_bench.py tc54  --hub COM3 --token-file ...                             # ~12.5 min, no injector
  py tools/s7_bench.py tc76  --hub COM3 --inj COM8 --token-file ...                  # 50 packets ~2.5 s apart, ~3 min
  py tools/s7_bench.py tc50  --hub COM3 --inj COM8 --token-file ...                  # mixed events, lost response, hub reset, ~8 min
  py tools/s7_bench.py tc46rel --hub COM3 --rec COM8 [--inj COM4]                   # release hub factory reset (TC-46-rel)
  py tools/s7_bench.py tc52  --hub COM3 --inj COM8 --token-file ... --outage stub|ap --events 60|120   # 30 min outage, ~35 min
  py tools/s7_bench.py beacon --tc TC-20 --hub COM3 --inj COM4 --wifi connected --token-file ...   # 1 h beacon (TC-20; TC-53b --wifi failing)
  py tools/s7_bench.py soak --hub COM3 --inj COM4 --token-file ... --hours 4                   # TC-77 soak (SC-11 analyzer)
  py tools/s7_bench.py rerun --tc TC-31 --tool s5_bench --token-file ... --expect HUB_BOOT -- boot --tc TC-31 --hub COM3 --inj COM4
  py tools/s7_bench.py tc24|tc32|tc72 --hub COM3 --token-file ...                         # S7 re-runs of the S3 bench tests (hub inject hook)
  py tools/s7_bench.py result --tc TC-54 --result PASS [--sha 666de79]                 # one summary_s7.csv row from the log
Add --rehearsal for a trial (log under test_logs/scratch, "not evidence").
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gateway_stub as gws  # noqa: E402
import logger  # noqa: E402
import s7_check  # noqa: E402

SPRINT = "S7"
EQUIPMENT = ("equipment: EQ-09 = this PC (gateway stub in the driver process); EQ-06 = spare ESP32-C3 with tools/injector; "
             "hub reset by the USB RTS line (A-37)")
AP_WAIT_S = 600                                        # TC-52 --outage ap: owner switches the router Wi-Fi by phone app
FLAG_HB, FLAG_EV, FLAG_EV_BOOT = 0x40, 0x60, 0x70      # ver 1; EVENT; EVENT + BOOT (spec 3.1)


class Fail(Exception):
    pass


def tree_dirty():
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=logger.REPO, capture_output=True, text=True)
    return bool(r.stdout.strip())


class Run:
    """Stub + hub capture (+ injector) for one TC. Closing writes the VERDICT note."""

    def __init__(self, a, tc, extra=(), release=False, stub=True):
        import s5_bench
        import s5_build
        self.a, self.tc, self.release = a, tc, release
        sprint = "scratch" if a.rehearsal else SPRINT
        self.path = logger.log_path(tc, sprint=sprint)
        self.gw_path = self.path[:-4] + ".gw.jsonl"
        for p in (self.path, self.gw_path):
            if os.path.exists(p):
                raise Fail("%s exists: a log is one run (move a failed setup to test_logs/invalid/)" % p)
        if not a.rehearsal and tree_dirty():
            raise Fail("tracked files are modified: commit before an evidence run (HEAD sha names the log)")
        self.sha = logger.git_sha7()
        self.ident = s5_build.fw_identity()
        if release:   # a release hub has no dump: the FW line is judged at the boot after an RTS reset (check_release_fw)
            fw = "fw_check=at boot (release build, expected FW %s hooks=0)" % s5_build.fmt(self.ident)
        else:
            fw = s5_bench.fw_check(a.hub)                   # exits before any log on a mismatch
        self.srv = None
        self.state = gws.State()
        token, v = None, None
        if stub:
            v = gws.load_validator()
            if v is None and not a.rehearsal:
                raise Fail("jsonschema is not installed: the stub cannot validate (TC-51), evidence refused")
            token = gws.read_token(a.token_file) if a.token_file else None
            if token is None and not a.rehearsal:
                raise Fail("--token-file is required for evidence (the token check is part of SC-05)")
            self.state = gws.State(token=token, validator=v)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self.srv = gws.make_server("0.0.0.0", a.port, self.gw_path, self.state)
            self.srv_t = threading.Thread(target=self.srv.serve_forever, daemon=True)
            self.srv_t.start()
        header = [h for h in logger.header_lines(tc, False) if not h.startswith("tool=")]
        header += ["tool=s7_bench.py (capture through tools/logger.py%s)" % (", gateway stub in process" if stub else ""),
                   "mode=%s" % ("rehearsal (not evidence)" if a.rehearsal else "evidence"), EQUIPMENT, fw]
        if stub:
            header += ["gateway_log=%s" % os.path.basename(self.gw_path), "stub_port=%d token=%s schema=%s" %
                       (a.port, "checked" if token else "unchecked", "on" if v else "unchecked")]
        header += list(extra)
        self.cap = logger.Capture(a.hub, 115200, self.path, header)
        self.inj = None
        print("log:", self.path)
        if stub:
            print("gateway log:", self.gw_path)

    def check_release_fw(self):
        """RTS reset, then the boot FW line must be HEAD's identity with dirty=0 hooks=0."""
        import s5_build
        m = self.mark()
        self.usb_reset()
        line, _ = self.wait_line(r"FW hub=", m, 15)
        want = "FW %s hooks=0" % s5_build.fmt(self.ident)
        ok = bool(line) and want in line and not self.ident[2]
        self.note("CHECK firmware line at boot is the HEAD release build (%s): %s" % (want, "ok" if ok else "FAIL (seen: %s)" % line))
        if not ok:
            raise Fail("the hub does not run the HEAD release build")
        if self.wait_line(r"^HUB running=", m, 15)[0] is None:
            raise Fail("no 'HUB running=' line after the boot")

    # ---- helpers
    def note(self, text):
        self.cap.note(text)
        print(text)

    def mark(self):
        return len(self.cap.lines)

    def wait_line(self, regex, since, timeout_s):
        rx = re.compile(regex)
        end, pos = time.time() + timeout_s, since
        while time.time() < end:
            n = len(self.cap.lines)
            while pos < n:
                if rx.search(self.cap.lines[pos]):
                    return self.cap.lines[pos], pos
                pos += 1
            time.sleep(0.05)
        return None, pos

    def command(self, text, answer, timeout_s=5):
        m = self.mark()
        self.cap.send(text)
        line, _ = self.wait_line(answer, m, timeout_s)
        if line is None:
            raise Fail("no answer to '%s'" % text)
        return line

    def usb_reset(self):
        self.note("STEP reset the hub by the USB RTS line")
        self.cap.ser.dtr = False
        self.cap.ser.rts = True
        time.sleep(0.1)
        self.cap.ser.rts = False

    def stored(self, pred=lambda r: True):
        out = []
        if not os.path.exists(self.gw_path):
            return out
        with open(self.gw_path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    if r.get("stored") and pred(r):
                        out.append(r)
        return out

    def wait_stored(self, pred, timeout_s, label):
        end = time.time() + timeout_s
        while time.time() < end:
            got = self.stored(pred)
            if got:
                return got[-1]
            time.sleep(0.2)
        raise Fail("timeout (%d s) waiting for %s at the gateway" % (timeout_s, label))

    def fresh_boot(self):
        """USB reset; wait for HUB_BOOT on serial, Wi-Fi up and the HUB_BOOT stored at the stub (a new epoch)."""
        ep0 = self.state.epoch
        m = self.mark()
        self.usb_reset()
        if self.wait_line(r"MSG msg_type=HUB_BOOT .* hub_seq=0", m, 30)[0] is None:
            raise Fail("no HUB_BOOT after the reset")
        if self.wait_line(r"^WIFI connected", m, 60)[0] is None:
            raise Fail("Wi-Fi did not connect within 60 s after boot (network, password or AP)")
        self.wait_stored(lambda r: r.get("epoch", 0) > ep0 and r["msg"].get("msg_type") == "HUB_BOOT", 30, "HUB_BOOT")
        self.note("STEP boot epoch %d at the gateway" % self.state.epoch)

    def dump_counters(self):
        m = self.mark()
        self.cap.send("dump")
        if self.wait_line(r"^DUMP end", m, 6)[0] is None:
            raise Fail("no dump")
        ctr = {}
        for ln in self.cap.lines[m:]:
            mm = re.search(r"node=(\d) .*last_counter=(\d+)", ln) or re.search(r"node (\d) .*last_counter=(\d+)", ln)
            if mm:
                ctr[int(mm.group(1))] = int(mm.group(2))
        return ctr

    def wait_empty(self, timeout_s=30):
        """Until the dump's UPLINK line shows fill=0 and nothing in flight (so a reset loses no generated message)."""
        end = time.time() + timeout_s
        while time.time() < end:
            m = self.mark()
            self.cap.send("dump")
            line, _ = self.wait_line(r"^UPLINK fill=", m, 6)
            if line and " fill=0 " in line and "in_flight=0" in line:
                return
            time.sleep(1.0)
        raise Fail("the uplink buffer did not empty within %d s" % timeout_s)

    def open_injector(self):
        import inject
        self.inj = inject.InjectorLink(self.a.inj, copies=5, spacing_ms=500)

    def send(self, node, ctr, state=1, flags=FLAG_EV, batt=90):
        import inject
        pkt = inject.signed(node, ctr, state, batt=batt, flags=flags)
        t = time.monotonic()
        self.note("INJ node=%d ctr=%d state=%d flags=0x%02X t_send_mono_ms=%d hex=%s" % (node, ctr, state, flags,
                                                                                       int((t - gws.T0) * 1000), pkt.hex()))
        if not self.inj.send(pkt):
            raise Fail("injector did not confirm the burst")
        return t

    def close(self, verdict, msg):
        if not self.a.rehearsal and logger.git_sha7() != self.sha:
            verdict, msg = "BLOCKED", "HEAD changed during the run: " + msg
        self.note("VERDICT %s %s" % (verdict, msg))
        self.cap.close()
        if self.inj:
            self.inj.s.close()
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
        if self.a.rehearsal:
            print("(rehearsal: not evidence, no row)")
        return {"PASS": 0, "FAIL": 1}.get(verdict, 3)


def analyzer(run, argv):
    """Runs s7_check with its output in the hub log too. Returns (verdict, last line)."""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = s7_check.main(argv)
    for ln in buf.getvalue().splitlines():
        run.note("ANALYZE " + ln)
    return ("PASS" if rc == 0 else "FAIL"), buf.getvalue().strip().splitlines()[-1]


# ------------------------------------------------------------------------------------------------ runs
def cmd_check(a):
    a.rehearsal = True
    r = Run(a, "S7-check")
    try:
        r.fresh_boot()
        r.wait_stored(lambda x: x["msg"].get("msg_type") == "HUB_STATUS", 75, "the first HUB_STATUS")
        rec = r.stored()
        return r.close("PASS", "setup ok: Wi-Fi up, token %s, %d messages stored" % (rec[-1].get("auth"), len(rec)))
    except Fail as e:
        bad = [x for x in open(r.gw_path, encoding="utf-8")] if os.path.exists(r.gw_path) else []
        return r.close("FAIL", "%s (stub saw %d requests)" % (e, len(bad)))


def cmd_tc54(a):
    r = Run(a, "TC-54", ["plan: fresh hub boot, then 11 consecutive HUB_STATUS (10 intervals 60 +/- 3 s by gateway arrival)"])
    try:
        r.fresh_boot()
        end = time.time() + 13.5 * 60
        while time.time() < end:
            n = len(r.stored(lambda x: x["epoch"] == r.state.epoch and x["msg"].get("msg_type") == "HUB_STATUS"))
            if n >= 11:
                break
            time.sleep(5)
        v, last = analyzer(r, ["tc54", "--gateway", r.gw_path])
        return r.close(v, last)
    except Fail as e:
        return r.close("FAIL", str(e))


def cmd_tc76(a):
    r = Run(a, "TC-76", ["plan: 50 packets on air (node 2, alternating WORN/NOT_WORN events), latency = stub arrival - "
                         "injector send start (same PC clock, radio time not subtracted), pass: all <= 5 s"])
    try:
        r.open_injector()
        # warm-up (first TC-76 try 2026-11-29, FAIL kept): with no stub before the run the hub sits in its 30 s retry
        # backoff (spec 10.2) and the first packets measure that wait. Measure only after one delivery and an empty buffer.
        r.wait_stored(lambda x: True, 75, "a first delivery after the stub started (retry backoff <= 30 s, or the next 60 s HUB_STATUS when the buffer is empty)")
        r.wait_empty(30)
        r.note("STEP warm-up done: hub delivered to this stub run, buffer empty")
        ctr0 = r.dump_counters().get(2, 0) + 100
        sends = []
        for i in range(50):
            ctr = ctr0 + i
            t = r.send(2, ctr, state=i % 2)
            sends.append((ctr, t))
            time.sleep(0.3)
        time.sleep(6)
        lat = []
        for ctr, t in sends:
            got = r.stored(lambda x: x["msg"].get("msg_type") == "PACKET" and x["msg"].get("node_id") == 2 and x["msg"].get("counter") == ctr)
            if not got:
                lat.append(None)
                continue
            arrival = gws.T0 + got[0]["mono_ms"] / 1000.0
            lat.append(round(arrival - t, 3))
        missing = [sends[i][0] for i, x in enumerate(lat) if x is None]
        vals = [x for x in lat if x is not None]
        over = [x for x in vals if x > 5.0]
        r.note("RESULT latencies_s=%s" % lat)
        r.note("RESULT n=%d max_s=%.3f mean_s=%.3f over_5s=%d missing=%s" % (len(vals), max(vals) if vals else -1,
                                                                            sum(vals) / len(vals) if vals else -1, len(over), missing))
        ok = len(vals) == 50 and not over
        return r.close("PASS" if ok else "FAIL", "%d of 50 within 5 s, max %.3f s%s" % (len(vals) - len(over), max(vals) if vals else -1,
                                                                                      ", missing ctr %s" % missing if missing else ""))
    except Fail as e:
        return r.close("FAIL", str(e))


def cmd_tc50(a):
    r = Run(a, "TC-50", ["plan: boot 1 = hub reset, heartbeat 60 / margin 0 by hook (OFFLINE after 120 s), PACKET events and "
                         "heartbeats on nodes 1-5, COMPLIANCE changes, BOOT=1 packet (NODE_REBOOT), replay (COUNTER_ANOMALY), "
                         "reset-counter 5 (COUNTER_RESET), fault nvs-write (HUB_FAULT), node 5 silent (NODE_OFFLINE), "
                         "HUB_STATUS every 60 s, one lost response; boot 2 = hub reset by RTS, more packets; "
                         "pass: every hub message stored exactly once with the same fields, lost response stored once"])
    try:
        r.open_injector()
        r.fresh_boot()
        ctr = {n: c + 1000 for n, c in r.dump_counters().items()}
        for n in range(1, 6):
            ctr.setdefault(n, 1000)
        r.command("set heartbeat 60", r"PPE_HOOK set heartbeat 60 ok")
        r.command("set margin 0", r"PPE_HOOK set margin 0 ok")

        def nxt(n, step=1):
            ctr[n] += step
            return ctr[n]
        for n in range(1, 6):                                   # all WORN: COMPLIANCE COMPLIANT
            r.send(n, nxt(n), 1, FLAG_EV)
        r.send(3, nxt(3), 0, FLAG_EV)                           # NON_COMPLIANT
        r.state.ctl({"lose": 1})                                # step 3: the next message is stored, its answer lost
        r.note("STEP stub: lose the answer of the next stored message")
        r.send(3, nxt(3), 1, FLAG_EV)                           # COMPLIANT again
        r.send(4, nxt(4, 70), 1, FLAG_EV_BOOT)                  # node 4 rebooted: PACKET + NODE_REBOOT (missed 69)
        r.send(2, ctr[2] - 5, 1, FLAG_EV)                       # replay: COUNTER_ANOMALY
        r.command("reset-counter 5", r"OK reset-counter node=5")  # COUNTER_RESET
        ctr[5] = 10
        r.send(5, nxt(5), 1, FLAG_HB)
        r.command("fault nvs-write", r"PPE_HOOK fault nvs-write")  # HUB_FAULT NVS_WRITE
        t_last5 = time.time()
        k = 0
        while time.time() - t_last5 < 135:                      # node 5 silent: NODE_OFFLINE after 120 s; 1-4 keep sending
            n = 1 + k % 4
            r.send(n, nxt(n), 1, FLAG_HB if k % 3 else FLAG_EV)
            k += 1
        r.wait_line(r"MSG msg_type=NODE_OFFLINE .*node_id=5", 0, 5)
        r.wait_empty(30)
        r.fresh_boot()                                          # step 4: second boot
        for i in range(8):
            n = 1 + i % 5
            r.send(n, nxt(n), 1, FLAG_EV)
        r.wait_empty(30)
        n_msgs = sum(1 for ln in r.cap.lines if re.search(r"^MSG msg_type=\w+ .* hub_seq=\d+", ln))
        r.note("STEP hub messages logged: %d" % n_msgs)
        v, last = analyzer(r, ["tc50", "--serial", r.path, "--gateway", r.gw_path, "--events", "50", "--boots", "2"])
        v51, last51 = analyzer(r, ["tc51", "--gateway", r.gw_path])
        r.note("RESULT TC-51 step 2/3 on this run: %s" % last51)
        return r.close(v, last)
    except Fail as e:
        return r.close("FAIL", str(e))


def hub_time(r):
    line = r.command("time", r"PPE_HOOK time t_ms=(\d+)")
    return int(re.search(r"t_ms=(\d+)", line).group(1))


def cmd_tc52(a):
    minutes = a.minutes
    r = Run(a, "TC-52" if a.events <= 100 else "TC-52b", [
        "plan: controlled setup (hub provisioned hb_s=3600, injected nodes send no heartbeats), node 1 held NOT_WORN, "
        "fresh boot, outage %d min by %s with %d events on node 2 (alternating states, so no COMPLIANCE), restore, "
        "analyzer tc52 (order, oldest missing, dropped + superseded, backoff, 2 s timeout)" %
        (minutes, "the stub answering 503" if a.outage == "stub" else "the access point switched off by the owner", a.events)])
    try:
        r.open_injector()
        r.fresh_boot()
        m = r.mark()
        r.cap.send("dump")
        line, _ = r.wait_line(r"^DUMP hub .*heartbeat_s=\d+ ", m, 6)
        hb = re.search(r"heartbeat_s=(\d+) ", line) if line else None
        r.note("CHECK hub heartbeat for TC-52: %s" % (hb.group(1) if hb else "no DUMP hub line"))
        if not hb or int(hb.group(1)) != 3600:
            raise Fail("the hub is not at heartbeat_s=3600 (provision: prov hb 3600, prov restart); line: %r" % (line,))
        ctr = {n: c + 1000 for n, c in r.dump_counters().items()}
        r.send(1, ctr.get(1, 1000) + 1, 0, FLAG_EV)          # node 1 NOT_WORN for the whole run
        r.wait_empty(30)
        if a.outage == "stub":
            r.state.ctl({"mode": "fail"})
            r.note("STEP outage start: stub answers 503")
        else:
            m = r.mark()
            r.note("OWNER ACTION: switch the access point OFF now")
            print(">>> switch the access point OFF now")
            if r.wait_line(r"^WIFI lost", m, AP_WAIT_S)[0] is None:     # the owner's router app needs time (2026-11-29)
                raise Fail("the hub did not lose Wi-Fi within %d s" % AP_WAIT_S)
        t_start = hub_time(r)
        r.note("STEP outage_start_hub_ms=%d" % t_start)
        period = minutes * 60.0 / a.events
        t0 = time.time()
        c2 = ctr.get(2, 1000)
        for i in range(a.events):
            while time.time() < t0 + i * period:
                time.sleep(0.2)
            c2 += 1
            r.send(2, c2, i % 2, FLAG_EV)
        while time.time() < t0 + minutes * 60.0:
            time.sleep(0.5)
        t_end = hub_time(r)
        r.note("STEP outage_end_hub_ms=%d" % t_end)
        if a.outage == "stub":
            r.state.ctl({"mode": "ok"})
            r.note("STEP restore: stub answers 200")
        else:
            r.note("OWNER ACTION: switch the access point ON now")
            print(">>> switch the access point ON now")
            if r.wait_line(r"^WIFI connected", r.mark(), AP_WAIT_S)[0] is None:
                raise Fail("the hub did not reconnect within %d s" % AP_WAIT_S)
        r.wait_empty(240)
        ep = r.state.epoch
        r.wait_stored(lambda x: x["epoch"] == ep and x["msg"].get("msg_type") == "HUB_STATUS" and
                      x["msg"]["detail"].get("uptime_s", 0) * 1000 > t_end, 90, "a HUB_STATUS generated after the restore")
        r.wait_empty(30)
        v, last = analyzer(r, ["tc52", "--serial", r.path, "--gateway", r.gw_path, "--outage-start", str(t_start),
                               "--outage-end", str(t_end), "--events", str(a.events)])
        v51, last51 = analyzer(r, ["tc51", "--gateway", r.gw_path, "--allow-gaps"])
        r.note("RESULT TC-51 step 2 (schema) on this run: %s" % last51)
        return r.close(v, last)
    except Fail as e:
        return r.close("FAIL", str(e))


def prov_show(r):
    import provision as pv
    line = r.command("prov show", r"^PROV role=hub")
    return pv.parse_show(line)


def text_after(path, marker_count):
    """The log text after the marker_count-th 'TX RESET' line (the recorder edge buffer restarts there)."""
    text = open(path, encoding="utf-8", errors="replace").read()
    parts = re.split(r"(?m)^.*\| TX RESET\s*$", text)
    return parts[marker_count] if len(parts) > marker_count else ""


def reprovision_test_key(r):
    """prov vest 1, then the public test key (the hub restarts after the key, B-05c). The key line is not echoed."""
    import provision as pv
    r.command("prov vest 1", r"^OK prov vest=1")
    m = r.mark()
    r.cap.note("TX prov key <hidden: public Appendix A test key>")
    r.cap.ser.write(("prov key %s\n" % pv.TEST_KEY_HEX).encode())
    if r.wait_line(r"^OK key stored", m, 5)[0] is None:
        raise Fail("no 'OK key stored' answer")
    if r.wait_line(r"^HUB running=1", m, 20)[0] is None:
        raise Fail("the hub did not come back running after the key")
    return m


def packet_part(r, checks):
    r.open_injector()
    m = r.mark()
    r.send(1, 10, 1, FLAG_EV)                                    # registry erased: L = 0, counter 10 is new
    line, _ = r.wait_line(r"MSG msg_type=PACKET vest_id=1 node_id=1 .*counter=10 ", m, 8)
    ok = line is not None
    checks.append(ok)
    r.note("CHECK packet from node 1 accepted after re-provisioning (MSG PACKET counter=10): %s" % ("ok" if ok else "FAIL"))


def cmd_tc46rel(a):
    """TC-46-rel (DECISIONS 2026-11-28 S6 close B) = TC-46 steps 1, 3, 4 on the hub RELEASE build."""
    import s5_motor as mo
    keys = ("vest", "key", "ssid", "pass", "gw", "token", "hb_s", "margin_s")
    r = Run(a, "TC-46-rel", ["recorder=%s (tools/edge_recorder, D8: GPIO 4 <- hub GPIO 5, GND common); injector=%s" % (a.rec, a.inj or "none"),
                             "plan: release FW check; factory-reset (refused, prov show unchanged); factory-reset CONFIRM "
                             "(restart, HUB_FAULT NO_KEY <= 2 s, KEY_FAULT pattern); re-provision vest 1 + test key "
                             "(no NO_KEY, no motor edges, packet accepted)"], release=True, stub=False)
    rec = logger.Capture(a.rec, 115200, r.path, None)
    checks = []
    try:
        time.sleep(0.5)
        rec.send("PING")
        if not rec.wait_for(lambda l: l.strip() == "PONG", 3):
            raise Fail("setup: the recorder does not answer PING")
        r.check_release_fw()
        show0 = prov_show(r)
        if show0.get("key") != "set":
            raise Fail("setup: the hub must be provisioned (key set) before TC-46-rel")
        r.note("STEP 1 factory-reset without CONFIRM")
        ans = r.command("factory-reset", r"^(OK|ERR) ")
        show1 = prov_show(r)
        ok = ans.startswith("ERR") and all(show0.get(k) == show1.get(k) for k in keys)
        checks.append(ok)
        r.note("CHECK step 1: answer '%s', prov show unchanged: %s" % (ans, "ok" if ok else "FAIL"))
        r.note("STEP 3 factory-reset CONFIRM")
        rec.send("RESET")
        if not rec.wait_for(lambda l: l.strip() == "READY", 3):
            raise Fail("setup: the recorder did not answer RESET")
        m = r.mark()
        r.cap.send("factory-reset CONFIRM")
        okl, _ = r.wait_line(r"^OK factory-reset", m, 4)
        fault, _ = r.wait_line(r"MSG msg_type=HUB_FAULT vest_id=\d+ code=NO_KEY t_ms=\d+", m, 25)
        time.sleep(16.0)                                         # >= 5 KEY_FAULT periods (2.3 s)
        t_ms = int(re.search(r"t_ms=(\d+)", fault).group(1)) if fault else None
        ok = okl is not None and fault is not None and t_ms <= 2000
        checks.append(ok)
        r.note("CHECK step 3: %s; HUB_FAULT NO_KEY %s: %s" % (okl or "no OK", ("%d ms after boot (limit 2000)" % t_ms) if fault else "MISSING",
                                                            "ok" if ok else "FAIL"))
        show2 = prov_show(r)
        ok = show2.get("key") == "not" and show2.get("vest") == "0" and show2.get("pass") == "not" and show2.get("token") == "not" \
            and "(default)" in show2.get("hb_s", "") and "(default)" in show2.get("margin_s", "")
        checks.append(ok)
        r.note("CHECK step 3: prov show erased %s: %s" % ({k: show2.get(k) for k in keys}, "ok" if ok else "FAIL"))
        rec.send("STAT")
        time.sleep(0.5)
        seg = text_after(r.path, 1)
        me = mo.motor_edges(seg)
        pat_ok, pat = mo.key_pattern(me)
        # motor channel only: on the RELEASE build hub GPIO 6 (marker) is never set up (pinMode is under
        # PPE_TEST_HOOKS in hub_motor_out.cpp), so the marker input floats; 2026-11-29 it showed ~5800 noise pairs / 10 s
        noise = [x for x in mo.noisy(seg) if x[0] == 0]
        ok = pat_ok and not noise
        checks.append(ok)
        r.note("CHECK step 3 KEY_FAULT pattern (%d edges): %s%s: %s" % (len(me), pat, ("; " + mo.noise_msg(noise)) if noise else "",
                                                                       "ok" if ok else "FAIL"))
        r.note("STEP 4 re-provision vest 1 + test key")
        rec.send("RESET")
        if not rec.wait_for(lambda l: l.strip() == "READY", 3):
            raise Fail("setup: the recorder did not answer RESET")
        m = reprovision_test_key(r)
        time.sleep(12.0)
        nokey = any(re.search(r"code=NO_KEY", ln) for ln in r.cap.lines[m:])
        show3 = prov_show(r)
        rec.send("STAT")
        time.sleep(0.5)
        me = mo.motor_edges(text_after(r.path, 2))
        ok = not nokey and show3.get("key_at_boot") == "1" and show3.get("provisioned") == "1" and len(me) == 0
        checks.append(ok)
        r.note("CHECK step 4: NO_KEY after the restart: %s; key_at_boot=%s provisioned=%s; motor edges in 12 s: %d (0 = no KEY_FAULT): %s"
               % (nokey, show3.get("key_at_boot"), show3.get("provisioned"), len(me), "ok" if ok else "FAIL"))
        if a.inj:
            packet_part(r, checks)
        rec.close()
        if not all(checks):
            return r.close("FAIL", "checks %s" % checks)
        if not a.inj:
            return r.close("INCOMPLETE", "steps 1, 3, 4 ok without the packet check (run tc46rel-pkt with the injector)")
        return r.close("PASS", "release hub: refused without CONFIRM; CONFIRM -> NO_KEY + KEY_FAULT; re-provisioned -> no KEY_FAULT, packet accepted")
    except Fail as e:
        rec.close()
        return r.close("FAIL", str(e))


def cmd_tc46rel_pkt(a):
    """The packet part of TC-46-rel step 4 alone (hub + injector), after a tc46rel run left the hub re-provisioned."""
    r = Run(a, "TC-46-rel-pkt", ["plan: release FW check, prov show provisioned, one packet from node 1 counter 10 accepted"], release=True, stub=False)
    checks = []
    try:
        r.check_release_fw()
        sh = prov_show(r)
        ok = sh.get("provisioned") == "1" and sh.get("key_at_boot") == "1"
        checks.append(ok)
        r.note("CHECK provisioned=%s key_at_boot=%s: %s" % (sh.get("provisioned"), sh.get("key_at_boot"), "ok" if ok else "FAIL"))
        packet_part(r, checks)
        return r.close("PASS" if all(checks) else "FAIL", "packet part of TC-46-rel step 4")
    except Fail as e:
        return r.close("FAIL", str(e))


RE_VERDICT = re.compile(r"(?:^|\| )VERDICT (PASS|FAIL|BLOCKED|INCOMPLETE)\b")
REANALYZE = {   # TC -> s7_check argv builder (log, gateway log); the driver ran the same analyzer
    "TC-54": lambda log, gw: ["tc54", "--gateway", gw],
    "TC-50": lambda log, gw: ["tc50", "--serial", log, "--gateway", gw, "--events", "50", "--boots", "2"],
}


def cmd_result(a, root=None):
    """Record one summary_s7.csv row from an evidence log (RULES: never a PASS before a real PASS).
    The row names the sha of the run (--sha, default HEAD). A run older than HEAD is accepted only if its firmware
    identity (log header) equals HEAD's, so the commits since touched no firmware."""
    import s5_build
    base = os.path.join(root, "test_logs") if root else None
    sha = a.sha or logger.git_sha7()
    path = logger.log_path(a.tc, sprint=SPRINT, sha=sha, root=base)
    if not os.path.exists(path):
        print("ERROR: no evidence log %s" % path)
        return 2
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if re.search(r"(?m)^# RESULT,", text):
        print("ERROR: this log already has a recorded result: refused")
        return 2
    if not re.search(r"(?m)^# sha=%s$" % re.escape(sha), text) or re.search(r"(?m)^# mode=rehearsal", text):
        print("ERROR: the log header is not an evidence run at %s: refused" % sha)
        return 2
    vs = [m.group(1) for m in (RE_VERDICT.search(l) for l in text.splitlines()) if m]
    if not vs or vs[-1] != a.result:
        print("ERROR: the log's VERDICT (%s) does not match the requested result %s: refused" % (vs[-1] if vs else "none", a.result))
        return 2
    if sha != logger.git_sha7():
        fw = re.search(r"(?m)^# .*hub=([0-9a-f]{8}) common=([0-9a-f]{8})", text)
        want = s5_build.fmt(s5_build.fw_identity()).split(" dirty")[0]
        if not fw or "hub=%s common=%s" % fw.groups() != want:
            print("ERROR: the run's firmware (%s) is not HEAD's (%s): re-run at HEAD" % (fw.group(0)[2:] if fw else "unknown", want))
            return 2
    if a.result == "PASS" and a.tc in REANALYZE:
        gw = path[:-4] + ".gw.jsonl"
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            rc = s7_check.main(REANALYZE[a.tc](path, gw))
        if rc != 0:
            print("ERROR: the analyzer no longer says PASS on this log: refused")
            return 2
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("# RESULT,%s,%s,%s\n" % (a.result, logger.now_iso(), a.note or ""))
    logger.append_summary(a.tc, a.result, sprint=SPRINT, sha=sha, root=base)
    print("recorded %s %s at %s" % (a.tc, a.result, sha))
    return 0


def dump_nodes(r):
    """{node: {'accepted': n, 'last_counter': c}} and the UPLINK wifi state from one dump."""
    m = r.mark()
    r.cap.send("dump")
    if r.wait_line(r"^DUMP end", m, 6)[0] is None:
        raise Fail("no dump")
    nodes, wifi = {}, None
    time.sleep(0.3)                                        # the UPLINK line follows DUMP end
    for ln in r.cap.lines[m:]:
        mm = re.search(r"^DUMP node=(\d) .*last_counter=(\d+) .*accepted=(\d+)(?: dup=(\d+))?", ln)
        if mm:
            nodes[int(mm.group(1))] = {"last_counter": int(mm.group(2)), "accepted": int(mm.group(3)),
                                       "dup": int(mm.group(4) or 0)}
        mw = re.search(r"^UPLINK .*\bwifi=(\w+)", ln)
        if mw:
            wifi = mw.group(1)
    return nodes, wifi


def cmd_beacon(a):
    """TC-20 re-run (Wi-Fi connected) or TC-53 beacon part (Wi-Fi association failing): one single-copy packet every
    10 s for --minutes (60 = 360 packets) on the beacon node, received = accepted delta in the hub dump; pass >= 99 %."""
    import inject
    want_wifi = a.wifi
    n_pkts = int(a.minutes * 6)
    ev = a.copies > 1
    plan = ("plan: step 1 one packet (5 copies) from each of nodes 1-5, all accepted; step 2 beacon node %d, one "
            "single-copy packet every 10 s for %g min (%d packets) with Wi-Fi %s; pass: accepted >= 99 %%"
            % (a.node, a.minutes, n_pkts, want_wifi))
    if ev:
        plan = ("plan: step 1 one packet (5 copies) from each of nodes 1-5, all accepted; step 2 node %d, one scripted event of %d "
                "copies %d ms apart every 10 s for %g min (%d events) with Wi-Fi %s; pass (owner deviation, DECISIONS 2026-11-30 "
                "S7 report 3): events with >= 1 copy accepted >= %g %% AND single packets (one single-copy packet of node %d "
                "5 s after each event, accepted delta) >= %g %%"
                % (a.node, a.copies, a.spacing, a.minutes, n_pkts, want_wifi, a.event_pass, a.probe_node, a.copy_pass))
    r = Run(a, a.tc, [plan]
          + (["reduced count, deadline: %d packets instead of 360 (DECISIONS 2026-11-30 fast-track cut list)" % n_pkts]
             if a.minutes < 60 else []))
    try:
        r.open_injector()                                  # 5 copies for step 1
        nodes0, wifi0 = dump_nodes(r)
        ok_wifi = {"connected": wifi0 == "CONNECTED", "off": wifi0 == "DISABLED"}.get(want_wifi, wifi0 not in (None, "CONNECTED", "DISABLED"))
        r.note("CHECK Wi-Fi state at start: %s (want %s): %s" % (wifi0, want_wifi, "ok" if ok_wifi else "FAIL"))
        if not ok_wifi:
            raise Fail("setup: the hub Wi-Fi state is %s, the run needs Wi-Fi %s" % (wifi0, want_wifi))
        ctr = {n: v["last_counter"] + 100 for n, v in nodes0.items()}
        for n in range(1, 6):
            ctr[n] = ctr.get(n, 100) + 1
            r.send(n, ctr[n], 1, FLAG_HB)
        time.sleep(1.0)
        nodes1, _ = dump_nodes(r)
        got = [n for n in range(1, 6) if nodes1.get(n, {}).get("accepted", 0) > nodes0.get(n, {}).get("accepted", 0)]
        ok1 = got == [1, 2, 3, 4, 5]
        r.note("CHECK step 1: accepted from nodes %s (want 1-5): %s" % (got, "ok" if ok1 else "FAIL"))
        r.inj.s.close()
        r.inj = inject.InjectorLink(a.inj, copies=a.copies, spacing_ms=a.spacing)
        acc0 = nodes1[a.node]["accepted"]
        pacc0 = nodes1.get(a.probe_node, {}).get("accepted", 0)
        m0 = r.mark()
        r.note("STEP 2 beacon: node %d, %d %s, 10 s apart" % (a.node, n_pkts, "events of %d copies" % a.copies if ev else "single-copy packets"))
        t0, sent, unconfirmed = time.time(), 0, 0
        for i in range(n_pkts):
            while time.time() < t0 + i * 10.0:
                time.sleep(0.1)
            ctr[a.node] += 1
            pkt = inject.signed(a.node, ctr[a.node], 1, batt=90, flags=FLAG_HB)
            if r.inj.send(pkt):
                sent += 1
            else:
                unconfirmed += 1
            if ev:                                         # single-packet check: one single-copy packet of the probe node at +5 s
                while time.time() < t0 + i * 10.0 + 5.0:
                    time.sleep(0.1)
                ctr[a.probe_node] += 1
                r.inj.copies = 1
                ok_s = r.inj.send(inject.signed(a.probe_node, ctr[a.probe_node], 1, batt=90, flags=FLAG_HB))
                r.inj.copies = a.copies
                if not ok_s:
                    unconfirmed += 1
            if i % 60 == 59:
                r.note("STEP beacon progress: %d of %d sent" % (i + 1, n_pkts))
        time.sleep(3.0)
        nodes2, wifi2 = dump_nodes(r)
        acc = nodes2[a.node]["accepted"] - acc0
        # one 5-copy burst is heard several times by the scanner, so 'dup' does not count copies (first try at bf1cfb5,
        # 1071 of 900, invalid): the single-packet rate is measured on single-copy packets of the probe node instead
        copies_rx = nodes2.get(a.probe_node, {}).get("accepted", 0) - pacc0
        wifi_lines = sum(1 for ln in r.cap.lines[m0:] if re.search(r"^WIFI attempt failed", ln))
        ok_wifi2 = {"connected": wifi2 == "CONNECTED", "off": wifi2 == "DISABLED" and wifi_lines == 0}.get(
            want_wifi, wifi2 not in ("CONNECTED", "DISABLED") and wifi_lines > 0)
        pct = 100.0 * acc / n_pkts
        r.note("RESULT beacon node=%d sent=%d unconfirmed=%d accepted=%d of %d = %.2f %%; Wi-Fi at end %s, failed Wi-Fi attempts "
               "during the beacon %d" % (a.node, sent, unconfirmed, acc, n_pkts, pct, wifi2, wifi_lines))
        r.note("CHECK Wi-Fi %s for the whole beacon (end state %s, %d failed attempts): %s" % (want_wifi, wifi2, wifi_lines,
                                                                                            "ok" if ok_wifi2 else "FAIL"))
        if ev:
            n_copies = n_pkts
            cpct = 100.0 * copies_rx / n_copies
            r.note("RESULT single packets node=%d accepted=%d of %d = %.2f %% (one single-copy packet 5 s after each event)"
                   % (a.probe_node, copies_rx, n_copies, cpct))
            ok_e = unconfirmed == 0 and pct >= a.event_pass
            ok_c = cpct >= a.copy_pass
            r.note("CHECK step 2 event level: %d of %d events = %.2f %% >= %g %% with every send confirmed: %s"
                   % (acc, n_pkts, pct, a.event_pass, "ok" if ok_e else "FAIL"))
            r.note("CHECK step 2 single packet: %d of %d copies = %.2f %% >= %g %%: %s" % (copies_rx, n_copies, cpct, a.copy_pass,
                                                                                       "ok" if ok_c else "FAIL"))
            if unconfirmed:
                return r.close("BLOCKED", "%d sends not confirmed by the injector (setup)" % unconfirmed)
            ok = ok1 and ok_e and ok_c and ok_wifi2
            return r.close("PASS" if ok else "FAIL", "events %d/%d = %.2f %% (>= %g %%), copies %d/%d = %.2f %% (>= %g %%), nodes 1-5 %s, "
                           "Wi-Fi %s" % (acc, n_pkts, pct, a.event_pass, copies_rx, n_copies, cpct, a.copy_pass,
                                         "ok" if ok1 else "MISSING", want_wifi))
        ok2 = unconfirmed == 0 and pct >= 99.0
        r.note("CHECK step 2: %.2f %% >= 99 %% with every send confirmed by the injector: %s" % (pct, "ok" if ok2 else "FAIL"))
        if unconfirmed:
            return r.close("BLOCKED", "%d sends not confirmed by the injector (setup)" % unconfirmed)
        ok = ok1 and ok2 and ok_wifi2
        return r.close("PASS" if ok else "FAIL", "beacon %d/%d = %.2f %% (>= 99 %%), nodes 1-5 %s, Wi-Fi %s" %
                       (acc, n_pkts, pct, "ok" if ok1 else "MISSING", want_wifi))
    except Fail as e:
        return r.close("FAIL", str(e))


def node_ctr(cap, timeout_s=4.0):
    """The node's last used counter from its 'show' answer (NODE ... ctr=<n>)."""
    cap.send("show")
    ln = cap.wait_for(lambda s: s.startswith("NODE run="), timeout_s)
    m = re.search(r"\bctr=(\d+)", ln or "")
    return int(m.group(1)) if m else None


def cmd_tc71(a):
    """TC-71 smoke (S7, DECISIONS 2026-11-30 fast-track: scripted events on a node through the hook, no hands): a real
    FOOT node with test hooks (sleep off, grace from provisioning) changes state by the 'adc' hook (2000 = WORN, 50 =
    NOT_WORN); each change is one real event (5 copies 500 ms apart, on air). An event counts as received if the hub has
    an ACC line of that node with a counter in (counter before, counter after] and the new state. Pass >= 99 %."""
    r = Run(a, a.tc, ["plan: real FOOT node %s (node %d, test hooks, sleep off) on air, %d state changes by the adc hook, one every "
                      "%g s, Wi-Fi connected, uplink posting; event received = hub ACC of node %d with a counter between the node's "
                      "counter before and after the change and the new state; pass >= 99 %% (smoke; full TC-71 in S9)"
                      % (a.node_port, a.node, a.events, a.period, a.node)]
            + (["reduced count, deadline: %d events on 1 node instead of 100 per node" % a.events] if a.events < 100 else
               ["smoke: 100 events on 1 node (S9 runs the full TC-71)"]))
    ncap = None
    try:
        nodes0, wifi0 = dump_nodes(r)
        ok_w = wifi0 == "CONNECTED"
        r.note("CHECK Wi-Fi state at start: %s (want CONNECTED): %s" % (wifi0, "ok" if ok_w else "FAIL"))
        if not ok_w:
            raise Fail("setup: the hub Wi-Fi is %s" % wifi0)
        t_wait = time.time() + 150                            # a sleeping node has no USB port: wait for a wake (heartbeat)
        while ncap is None:
            try:
                ncap = logger.Capture(a.node_port, 115200, r.path[:-4] + ".node.log", ["node capture for %s" % r.path])
            except Exception:
                if time.time() > t_wait:
                    raise Fail("setup: node port %s did not appear within 150 s" % a.node_port)
                time.sleep(0.3)
        ncap.send("sleep off")
        time.sleep(1.0)
        ncap.send("adc 50")                                   # start NOT_WORN
        time.sleep(a.period)
        c_start = node_ctr(ncap)
        if c_start is None:
            raise Fail("setup: the node does not answer 'show'")
        r.note("STEP node counter at start %d; %d events follow" % (c_start, a.events))
        events = []
        state = 0
        t0 = time.time()
        for i in range(a.events):
            while time.time() < t0 + i * a.period:
                time.sleep(0.05)
            c0 = node_ctr(ncap)
            state ^= 1
            ncap.send("adc %d" % (2000 if state else 50))
            while time.time() < t0 + (i + 1) * a.period - 1.0:
                time.sleep(0.05)
            c1 = node_ctr(ncap)
            events.append((i, state, c0, c1))
            if i % 20 == 19:
                r.note("STEP tc71 progress: %d of %d events" % (i + 1, a.events))
        time.sleep(3.0)
        acc = []
        for ln in r.cap.lines:
            m = re.search(r"^ACC .*\bnode=(\d) ctr=(\d+) state=(\d)", ln)
            if m and int(m.group(1)) == a.node:
                acc.append((int(m.group(2)), int(m.group(3))))
        got, lost, bad = 0, [], []
        for i, st, c0, c1 in events:
            if c0 is None or c1 is None or c1 <= c0:
                bad.append(i)
                continue
            if any(c0 < c <= c1 and s == st for c, s in acc):
                got += 1
            else:
                lost.append(i)
        n = len(events) - len(bad)
        pct = 100.0 * got / n if n else 0.0
        r.note("RESULT tc71 node=%d events=%d judged=%d received=%d = %.2f %%; lost %s; no node counter change (setup) %s"
               % (a.node, len(events), n, got, pct, lost[:20], bad[:20]))
        if len(bad) > len(events) // 10:
            return r.close("BLOCKED", "%d of %d state changes made no node transmission (setup)" % (len(bad), len(events)))
        ok = pct >= 99.0
        r.note("CHECK event reception %.2f %% >= 99 %%: %s" % (pct, "ok" if ok else "FAIL"))
        return r.close("PASS" if ok else "FAIL", "TC-71 smoke %d/%d events = %.2f %% (>= 99 %%), real node %d on air, Wi-Fi connected"
                       % (got, n, pct, a.node))
    except Fail as e:
        return r.close("FAIL", str(e))
    finally:
        if ncap:
            if not a.leave_awake:                              # --leave-awake: the caller factory-resets the node next
                try:
                    ncap.send("sleep on")
                except Exception:
                    pass
            ncap.close()


def cmd_tc51(a):
    """TC-51 row from the TC-50 log analysis (DECISIONS 2026-11-30 S7 report 2 Q5 A): step 1 = the host serializer tests
    tagged TC-51 (test/host binary output given with --host-out), steps 2-3 = s7_check tc51 (schema of every stored
    message, hub_seq gap-free per epoch) on the gateway file of a TC-50 evidence run. No board is used."""
    import s7_check
    import contextlib
    import io
    repo = os.path.dirname(HERE)
    src = os.path.join(repo, "test_logs", "S7", a.from_log + ".gw.jsonl")
    if not os.path.exists(src):
        sys.exit("ERROR: no gateway file %s" % src)
    path = logger.log_path("TC-51", sprint="S7")
    if os.path.exists(path):
        sys.exit("ERROR: %s already exists" % path)
    if subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=repo).returncode != 0:
        sys.exit("ERROR: tracked files are modified: commit before an evidence run (HEAD sha names the log)")
    host = [ln.rstrip() for ln in open(a.host_out, encoding="utf-8", errors="replace") if "\tTC-51\t" in ln or ln.startswith("SUMMARY")]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for h in ["tc=TC-51", "sha=%s" % logger.git_sha7(), "date=%s" % logger.now_iso(),
                  "tool=s7_bench.py tc51 (no board: host tests + analysis of %s)" % a.from_log, "mode=evidence",
                  "method: DECISIONS 2026-11-30 S7 report 2 Q5 A (TC-51 row from the TC-50 log analysis)",
                  "gateway_log=%s.gw.jsonl" % a.from_log]:
            f.write("# %s\n" % h)
    tests = [ln for ln in host if ln.startswith("TEST")]
    ok1 = bool(tests) and all("\tPASS" in ln for ln in tests) and any(re.search(r"\bfailed=0\b", ln) for ln in host
                                                                       if ln.startswith("SUMMARY"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = s7_check.main(["tc51", "--gateway", src])
    out = buf.getvalue().strip().splitlines()
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        def note(s):
            f.write("%s | %s\n" % (logger.now_iso(), s))
        for ln in host:
            note("HOST " + ln)
        note("CHECK step 1 host serializer tests TC-51 (every msg_type): %s" % ("ok" if ok1 else "FAIL"))
        for ln in out:
            note("ANALYZE " + ln)
        ok2 = rc == 0
        note("CHECK steps 2-3 on %s (schema of every stored message, hub_seq gap-free per epoch): %s" % (a.from_log, "ok" if ok2 else "FAIL"))
        v = "PASS" if ok1 and ok2 else "FAIL"
        note("VERDICT %s TC-51: host serializer %s, %s" % (v, "ok" if ok1 else "FAIL", out[-1] if out else "no analyzer output"))
    print("log: %s" % path)
    print("VERDICT %s" % v)
    return 0 if v == "PASS" else 1


def cmd_soak(a):
    """TC-77 (S7: 4 h preliminary, S9: 24 h): the rig running normally. Nodes 1-5 by the injector, one heartbeat each per
    minute and a state change every 10 min per node (staggered), gateway stub storing everything, Wi-Fi connected.
    Analyzer: tools/soak_monitor.py (SC-11): 0 unplanned hub resets, 0 unplanned node reboots, heap low-water >= 99 %."""
    import soak_monitor
    import contextlib
    import io
    total_h = a.warmup + a.hours
    r = Run(a, a.tc, ["plan: %g h warm-up + %g h judged; injector nodes 1-5 heartbeat every 60 s, WORN/NOT_WORN change every 10 min "
                      "per node (staggered 2 min); hub HEAP line every 60 s; analyzer soak_monitor --hours %g --warmup-h %g (heap start "
                      "value after the warm-up, DECISIONS 2026-11-30 Q6 A)" % (a.warmup, a.hours, a.hours, a.warmup)])
    try:
        r.open_injector()
        r.fresh_boot()
        ctr = {n: c + 1000 for n, c in r.dump_counters().items()}
        state = {n: 1 for n in range(1, 6)}
        t0 = time.time()
        end = t0 + total_h * 3600.0
        minute = 0
        while time.time() < end:
            for n in range(1, 6):
                ctr[n] = ctr.get(n, 1000) + 1
                change = minute % 10 == (2 * (n - 1)) % 10 and minute > 0
                if change:
                    state[n] ^= 1
                r.send(n, ctr[n], state[n], FLAG_EV if change else FLAG_HB)
            minute += 1
            if minute % 30 == 0:
                r.note("STEP soak progress: %d min of %d" % (minute, int(total_h * 60)))
            while time.time() < t0 + minute * 60.0 and time.time() < end:
                time.sleep(0.5)
        r.wait_empty(60)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = soak_monitor.main(["--serial", r.path, "--gateway", r.gw_path, "--hours", str(a.hours), "--warmup-h", str(a.warmup)])
        for ln in buf.getvalue().splitlines():
            r.note("ANALYZE " + ln)
        last = buf.getvalue().strip().splitlines()[-1] if buf.getvalue().strip() else "no analyzer output"
        return r.close("PASS" if rc == 0 else "FAIL", last)
    except Fail as e:
        return r.close("FAIL", str(e))


RERUN_TOOLS = ("s5_bench", "s5_motor", "s6_bench")


def cmd_rerun(a):
    """S7 re-run of an S5 test with the gateway stub (test plan 6: 'From S7 the gateway stub'). The S5 driver captures
    the hub serial into test_logs/S7/<TC>_<sha7>.log (--sprint S7) while this process runs the stub into
    <TC>_<sha7>.gw.jsonl; then s7_check uplink (last boot complete + --expect messages stored). The final VERDICT line
    appended to the log is PASS only if the S5 analyzer verdict and the uplink check both pass."""
    if a.tool not in RERUN_TOOLS:
        raise Fail("--tool must be one of %s" % (RERUN_TOOLS,))
    if tree_dirty():
        raise Fail("tracked files are modified: commit before an evidence run (HEAD sha names the log)")
    sha = logger.git_sha7()
    path = logger.log_path(a.tc, sprint=SPRINT)
    gw_path = path[:-4] + ".gw.jsonl"
    for p in (path, gw_path):
        if os.path.exists(p):
            raise Fail("%s exists: a log is one run (move a failed setup to test_logs/invalid/)" % p)
    v = gws.load_validator()
    token = gws.read_token(a.token_file) if a.token_file else None
    if v is None or token is None:
        raise Fail("the stub needs jsonschema and --token-file for evidence")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    state = gws.State(token=token, validator=v)
    srv = gws.make_server("0.0.0.0", a.port, gw_path, state)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    rest = [x for x in a.rest if x != "--"]
    if a.tool == "s6_bench":                               # s6_bench names the log after its subcommand (tc43 -> TC-43)
        if not rest or "TC-" + rest[0][2:] != a.tc:
            raise Fail("the s6_bench subcommand must match --tc %s" % a.tc)
    elif "--tc" not in rest or rest[rest.index("--tc") + 1] != a.tc:
        raise Fail("the driver arguments must carry the same --tc %s" % a.tc)
    cmd = [sys.executable, os.path.join(HERE, a.tool + ".py"), "--sprint", SPRINT] + rest
    print("stub on :%d -> %s; running: %s" % (a.port, gw_path, " ".join(cmd[1:])))
    try:
        rc = subprocess.run(cmd, cwd=logger.REPO).returncode
        time.sleep(a.drain)                                        # let the hub deliver its tail before the stub stops
    finally:
        srv.shutdown()
        srv.server_close()
    if not os.path.exists(path):
        print("ERROR: the driver wrote no log at %s (rc %d)" % (path, rc))
        return 2
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    vs = re.findall(r"(?m)^(?:\S+ \| )?VERDICT (PASS|FAIL|BLOCKED)\b(.*)$", text)
    v5 = vs[-1][0] if vs else "NONE"
    import contextlib
    import io
    argv = ["uplink", "--serial", path, "--gateway", gw_path]
    for e in a.expect or []:
        argv += ["--expect", e]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc7 = s7_check.main(argv)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("%s | NOTE S7 re-run: gateway stub log %s (token checked, schema on), driver exit %d, S5 verdict %s\n"
                % (logger.now_iso(), os.path.basename(gw_path), rc, v5))
        for ln in buf.getvalue().splitlines():
            f.write("%s | ANALYZE %s\n" % (logger.now_iso(), ln))
        final = "PASS" if v5 == "PASS" and rc7 == 0 else ("BLOCKED" if v5 == "BLOCKED" else "FAIL")
        f.write("%s | VERDICT %s S7 re-run: S5 analyzer %s, uplink %s\n" % (logger.now_iso(), final, v5, "PASS" if rc7 == 0 else "FAIL"))
    if logger.git_sha7() != sha:
        print("WARNING: HEAD changed during the run")
    print("VERDICT %s (S5 analyzer %s, uplink %s)" % (final, v5, "PASS" if rc7 == 0 else "FAIL"))
    return {"PASS": 0, "FAIL": 1}.get(final, 3)


def snap(r):
    """inject.parse_dump of one fresh dump: {'g': {...}, 'n': {node: {...}}}."""
    import inject
    m = r.mark()
    r.cap.send("dump")
    if r.wait_line(r"^DUMP end", m, 6)[0] is None:
        raise Fail("no dump")
    return inject.parse_dump(r.cap.lines[m:])


def hook_inject(r, pkts, pace_s=0.03):
    """Packets through the hub serial hook 'inject <hex>' (same queue as the radio callback)."""
    for p in pkts:
        r.cap.send("inject " + p.hex())
        time.sleep(pace_s)
    time.sleep(0.5)


def hub_ms(r):
    return hub_time(r)


def cmd_tc24(a):
    """TC-24 bench re-run (counter rule and persistence) with the S7 gateway: COUNTER_ANOMALY stored at the gateway.
    Packets through the hub inject hook (deterministic copies; same queue and pipeline as the radio path)."""
    import inject
    node = 1
    r = Run(a, "TC-24", ["plan: node %d via the hub inject hook; step 1 five copies of one packet 300 ms apart: accepted +1, "
                         "dup +4, last_seen set by the first copy only; step 2 100 older packets after it: replay +100, "
                         "accepted +0, COUNTER_ANOMALY on serial and stored at the gateway; step 3 wait 3 s, reset the hub, "
                         "replay the last accepted packet: not accepted, last_counter kept" % node])
    checks = []
    try:
        r.fresh_boot()
        s0 = snap(r)
        c = s0["n"][node]["last_counter"] + 1000
        pkt = inject.signed(node, c, 1)
        t_first = hub_ms(r)
        for i in range(5):
            r.cap.send("inject " + pkt.hex())
            time.sleep(0.3)
        time.sleep(0.5)
        s1 = snap(r)
        d = inject.diff(s0, s1)
        ls = s1["n"][node]["last_seen_ms"]
        ok = d.get("n%d.accepted" % node) == 1 and d.get("n%d.dup" % node) == 4 and t_first <= ls <= t_first + 250
        checks.append(ok)
        r.note("CHECK step 1: diff %s, last_seen_ms %d (first copy sent at hub %d ms, the last at ~%d ms): %s"
               % (d, ls, t_first, t_first + 1200, "ok" if ok else "FAIL"))
        m2 = r.mark()
        hook_inject(r, [inject.signed(node, c - 1 - i, 1) for i in range(100)])
        s2 = snap(r)
        d = inject.diff(s1, s2)
        anomalies = [ln for ln in r.cap.lines[m2:] if re.search(r"MSG msg_type=COUNTER_ANOMALY vest_id=1 node_id=%d " % node, ln)]
        ok = d.get("n%d.replay" % node) == 100 and not d.get("n%d.accepted" % node) and len(anomalies) >= 1
        checks.append(ok)
        r.note("CHECK step 2: diff %s, COUNTER_ANOMALY lines %d: %s" % (d, len(anomalies), "ok" if ok else "FAIL"))
        r.wait_empty(30)
        stored = r.stored(lambda x: x["msg"].get("msg_type") == "COUNTER_ANOMALY" and x["msg"].get("node_id") == node)
        ok = len(stored) >= 1 and len(stored) == len(anomalies)
        checks.append(ok)
        r.note("CHECK S7: COUNTER_ANOMALY stored at the gateway %d (serial %d): %s" % (len(stored), len(anomalies), "ok" if ok else "FAIL"))
        time.sleep(3.0)                                       # >= 2 s after the last copy: the persist task wrote it
        r.fresh_boot()
        s3 = snap(r)
        r.cap.send("inject " + pkt.hex())
        time.sleep(1.0)
        s4 = snap(r)
        d = inject.diff(s3, s4)
        n4 = s4["n"][node]
        ok = s3["n"][node]["last_counter"] == c and not d.get("n%d.accepted" % node) and (d.get("n%d.dup" % node, 0) + d.get("n%d.replay" % node, 0)) == 1
        checks.append(ok)
        r.note("CHECK step 3: after the reset last_counter %d (want %d), replayed packet diff %s, node now %s: %s"
               % (s3["n"][node]["last_counter"], c, d, n4, "ok" if ok else "FAIL"))
        r.wait_empty(30)
        return r.close("PASS" if all(checks) else "FAIL", "checks %s" % checks)
    except Fail as e:
        return r.close("FAIL", str(e))


def tc32_cases_at(node, base):
    """inject.tc32_cases with every counter moved up by base (the hub's node keeps its earlier last_counter)."""
    import inject
    import gen_vectors as gv
    good = inject.signed(node, base + 1)
    cases = []
    cases += [inject.signed(node, base + i + 1) for i in range(30)]
    cases += [inject.signed(node, base + 30) for _ in range(20)]
    cases += [inject.signed(node, base + i + 1) for i in range(8)]
    for _ in range(5):
        cases += [good[:20], good + b"\x00"]
    cases += [gv.adv(gv.payload((v << 6) | 0x20, 1, node, 1, 90, base + 40)) for v in [0, 2, 3, 0, 2, 3, 0]]
    cases += [gv.adv(gv.payload(0x60, 2 + i, node, 1, 90, base + 40)) for i in range(12)]
    cases += [gv.adv(gv.payload(0x60, 1, n, 1, 90, base + 40)) for n in [0, 6, 0xFF] * 3]
    for i in range(15):
        bad = bytearray(inject.signed(node, base + 41 + i))
        bad[-1 - (i % 8)] ^= 0x01
        cases.append(bytes(bad))
    cases += [gv.adv(gv.payload(0x60, 1, node, st, 90, base + 40)) for st in [2, 0xFF, 3, 0x80, 2, 0xFF]]
    return cases


def cmd_tc32(a):
    """TC-32 re-run with the S7 step 3: the diag counters of the next HUB_STATUS equal the dump taken right after it."""
    import inject
    node = 2
    want = {"g.drop_ver": 7, "g.drop_vest": 12, "g.drop_node": 9, "g.drop_state": 6, "n%d.accepted" % node: 30,
            "n%d.dup" % node: 20, "n%d.replay" % node: 8, "n%d.hmac_fail" % node: 15}
    r = Run(a, "TC-32", ["plan: 117 crafted packets via the hub inject hook (10 bad length, 7 version, 12 vest, 9 node, 15 HMAC, "
                         "6 state, 20 dup, 8 replay, 30 accepted on node %d); dump deltas = the injected numbers (rx_total and "
                         "drop_len also count room traffic: >= 117 and >= 10); S7: next HUB_STATUS diag = dump right after it" % node])
    checks = []
    try:
        r.fresh_boot()                                        # a known gateway epoch for the HUB_STATUS lookup
        s0 = snap(r)
        base = s0["n"][node]["last_counter"] + 1000
        cases = tc32_cases_at(node, base)
        r.note("STEP inject %d packets" % len(cases))
        hook_inject(r, cases)
        s1 = snap(r)
        d = inject.diff(s0, s1)
        got = {k: d.get(k, 0) for k in want}
        rx, dl = d.get("g.rx_total", 0), d.get("g.drop_len", 0)
        ok = got == want and rx >= 117 and dl >= 10
        checks.append(ok)
        r.note("CHECK step 2: deltas %s (want %s); rx_total +%d (>= 117, room traffic +%d), drop_len +%d (>= 10): %s"
               % (got, want, rx, rx - 117, dl, "ok" if ok else "FAIL"))
        m = r.mark()
        line, _ = r.wait_line(r"MSG msg_type=HUB_STATUS .* hub_seq=(\d+)", m, 75)
        if not line:
            raise Fail("no HUB_STATUS within 75 s")
        s2 = snap(r)
        seq = int(re.search(r"hub_seq=(\d+)", line).group(1))
        r.wait_empty(30)
        st = r.stored(lambda x: x["epoch"] == r.state.epoch and x["hub_seq"] == seq and x["msg"].get("msg_type") == "HUB_STATUS")
        if not st:
            raise Fail("HUB_STATUS hub_seq %d not stored at the gateway" % seq)
        diag = st[-1]["msg"]["detail"]["diag"]
        bad = []
        for k in ("drop_ver", "drop_vest", "drop_node", "drop_state"):
            if diag[k] != s2["g"][k]:
                bad.append("%s %d != dump %d" % (k, diag[k], s2["g"][k]))
        for k in ("rx_total", "drop_len"):
            if not (0 <= s2["g"][k] - diag[k] <= 100):
                bad.append("%s %d vs dump %d (room traffic margin 100)" % (k, diag[k], s2["g"][k]))
        names = {"hmac_fail": "hmac_fail", "dup_count": "dup", "replay_count": "replay", "gap_count": "gap", "accepted": "accepted"}
        for nd in diag["nodes"]:
            for jk, dk in names.items():
                if nd[jk] != s2["n"][nd["node_id"]][dk]:
                    bad.append("node %d %s %d != dump %d" % (nd["node_id"], jk, nd[jk], s2["n"][nd["node_id"]][dk]))
        ok = not bad
        checks.append(ok)
        r.note("CHECK S7 step 3: HUB_STATUS hub_seq %d diag vs dump: %s" % (seq, "ok (all equal)" if ok else "; ".join(bad)))
        return r.close("PASS" if all(checks) else "FAIL", "checks %s" % checks)
    except Fail as e:
        return r.close("FAIL", str(e))


def cmd_tc72(a):
    """TC-72 re-run step 4: processing time with Wi-Fi active (uplink posting while packets are injected)."""
    import inject
    r = Run(a, "TC-72", ["plan: fresh boot; 1000 valid packets (nodes 1-5) via the hub inject hook at ~30/s while the uplink "
                         "posts (Wi-Fi connected); then a burst of 25 (5 nodes x 5 copies), hook lines 5 ms apart; pass: proc max <= "
                         "10 ms, over_10ms 0, queue_full 0, burst 25/25 processed (accepted +1, dup +4 per node), UPL ok lines seen"])
    try:
        r.fresh_boot()
        s0 = snap(r)
        ctr = {n: s0["n"][n]["last_counter"] + 1000 for n in range(1, 6)}
        m = r.mark()
        pk = []
        for i in range(1000):
            n = 1 + i % 5
            ctr[n] += 1
            pk.append(inject.signed(n, ctr[n], i % 2))
        r.note("STEP inject 1000 packets")
        hook_inject(r, pk, pace_s=0.033)
        s1 = snap(r)
        burst = []
        for n in range(1, 6):
            ctr[n] += 1
            burst += [inject.signed(n, ctr[n], 1)] * 5
        r.note("STEP burst of 25, hook lines paced 5 ms apart (DECISIONS 2026-11-30 Q3 A: one write overflowed the hub serial RX)")
        for p in burst:
            r.cap.ser.write(("inject %s\n" % p.hex()).encode())
            time.sleep(0.005)
        time.sleep(3.0)
        s2 = snap(r)
        d = inject.diff(s1, s2)
        burst_ok = all(d.get("n%d.accepted" % n) == 1 and d.get("n%d.dup" % n) == 4 for n in range(1, 6))
        upl_ok = sum(1 for ln in r.cap.lines[m:] if ln.startswith("UPL ok"))
        mm = r.mark()
        r.cap.send("dump")
        r.wait_line(r"^DUMP end", mm, 6)
        text = "\n".join(r.cap.lines[mm:])
        p = re.search(r"DUMP proc count=(\d+) last_us=(\d+) max_us=(\d+) avg_us=(\d+) over_10ms=(\d+)", text)
        q = re.search(r"DUMP queue fill=\d+ depth=\d+ max_fill=(\d+) queue_full=(\d+)", text)
        count, mx, avg, over = int(p.group(1)), int(p.group(3)), int(p.group(4)), int(p.group(5))
        qfull = int(q.group(2))
        ok = count >= 1025 and mx <= 10000 and over == 0 and qfull == 0 and burst_ok and upl_ok > 0
        r.note("RESULT processed %d, max %d us, avg %d us, over_10ms %d, queue max_fill %s, queue_full %d; burst diff %s; "
               "UPL ok lines during the run %d" % (count, mx, avg, over, q.group(1), qfull, d, upl_ok))
        return r.close("PASS" if ok else "FAIL", "max %d us over %d packets, over_10ms %d, queue_full %d, burst %s, Wi-Fi uplink active (%d posts ok)"
                       % (mx, count, over, qfull, "25/25" if burst_ok else "INCOMPLETE", upl_ok))
    except Fail as e:
        return r.close("FAIL", str(e))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn, inj in (("check", cmd_check, False), ("tc54", cmd_tc54, False), ("tc76", cmd_tc76, True), ("tc50", cmd_tc50, True),
                          ("tc24", cmd_tc24, False), ("tc32", cmd_tc32, False), ("tc72", cmd_tc72, False)):
        p = sub.add_parser(name)
        p.add_argument("--hub", required=True)
        if inj:
            p.add_argument("--inj", required=True)
        p.add_argument("--port", type=int, default=8080, help="stub TCP port (the hub's provisioned gw port)")
        p.add_argument("--token-file")
        p.add_argument("--rehearsal", action="store_true")
        p.set_defaults(fn=fn)
    p = sub.add_parser("tc46rel")
    p.add_argument("--hub", required=True); p.add_argument("--rec", required=True); p.add_argument("--inj")
    p.add_argument("--rehearsal", action="store_true"); p.set_defaults(fn=cmd_tc46rel)
    p = sub.add_parser("tc46rel-pkt")
    p.add_argument("--hub", required=True); p.add_argument("--inj", required=True)
    p.add_argument("--rehearsal", action="store_true"); p.set_defaults(fn=cmd_tc46rel_pkt)
    p = sub.add_parser("tc52")
    p.add_argument("--hub", required=True); p.add_argument("--inj", required=True)
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.add_argument("--outage", choices=("stub", "ap"), required=True)
    p.add_argument("--events", type=int, required=True, help="60 (all delivered) or 120 (dropped = generated - superseded - 100)")
    p.add_argument("--minutes", type=float, default=30.0)
    p.set_defaults(fn=cmd_tc52)
    p = sub.add_parser("beacon")
    p.add_argument("--tc", required=True, help="TC-20 (Wi-Fi connected) or TC-53b (Wi-Fi association failing)")
    p.add_argument("--hub", required=True); p.add_argument("--inj", required=True)
    p.add_argument("--wifi", choices=("connected", "failing", "off"), required=True, help="off: hub without Wi-Fi settings (uplink DISABLED)")
    p.add_argument("--node", type=int, default=3); p.add_argument("--minutes", type=float, default=60.0)
    p.add_argument("--copies", type=int, default=1, help="5 = scripted events (DECISIONS 2026-11-30 S7 report 3)")
    p.add_argument("--spacing", type=int, default=500, help="ms between copies")
    p.add_argument("--probe-node", type=int, default=4, help="node of the single-copy packets (event mode)")
    p.add_argument("--event-pass", type=float, default=99.0); p.add_argument("--copy-pass", type=float, default=94.0)
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.set_defaults(fn=cmd_beacon)
    p = sub.add_parser("tc51")
    p.add_argument("--from-log", required=True, help="TC-50 evidence log name, e.g. TC-50_7992814")
    p.add_argument("--host-out", required=True, help="output of test/host ppe_host_tests.exe")
    p.set_defaults(fn=cmd_tc51)
    p = sub.add_parser("tc71")
    p.add_argument("--tc", default="TC-71"); p.add_argument("--hub", required=True); p.add_argument("--node-port", required=True)
    p.add_argument("--node", type=int, default=1); p.add_argument("--events", type=int, default=100)
    p.add_argument("--period", type=float, default=8.0, help="s per event (node grace must be shorter)")
    p.add_argument("--leave-awake", action="store_true", help="do not send 'sleep on' at the end")
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.set_defaults(fn=cmd_tc71)
    p = sub.add_parser("soak")
    p.add_argument("--tc", default="TC-77"); p.add_argument("--hub", required=True); p.add_argument("--inj", required=True)
    p.add_argument("--hours", type=float, default=4.0, help="judged hours after the warm-up")
    p.add_argument("--warmup", type=float, default=1.0, help="hours before the heap start value (Q6 A: 1)")
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file"); p.add_argument("--rehearsal", action="store_true")
    p.set_defaults(fn=cmd_soak)
    p = sub.add_parser("rerun")
    p.add_argument("--tc", required=True); p.add_argument("--tool", required=True, choices=RERUN_TOOLS)
    p.add_argument("--expect", action="append"); p.add_argument("--drain", type=float, default=20.0)
    p.add_argument("--port", type=int, default=8080); p.add_argument("--token-file", required=True)
    p.add_argument("rest", nargs=argparse.REMAINDER, help="-- <driver subcommand and its arguments>")
    p.set_defaults(fn=cmd_rerun)
    p = sub.add_parser("result")
    p.add_argument("--tc", required=True); p.add_argument("--result", required=True, choices=("PASS", "FAIL", "BLOCKED", "INCOMPLETE"))
    p.add_argument("--sha", help="sha7 of the run (default HEAD)"); p.add_argument("--note")
    p.set_defaults(fn=cmd_result)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except Fail as e:
        print("ERROR:", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
