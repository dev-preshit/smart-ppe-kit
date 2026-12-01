#!/usr/bin/env python3
"""s6_bench.py - S6 bench driver for the provisioning tests (TEST TOOL, not shipped).

  py tools/s6_bench.py tc40 --port COM4      # TC-40 node provisioning: write all, power-cycle + show, out-of-range one by one
  py tools/s6_bench.py tc41 --port COM3      # TC-41 steps 1-3 hub provisioning: the same for the hub
  py tools/s6_bench.py tc41-4                # TC-41 step 4 (+ TC-44 step 3): OFFLINE time with prov hb 60, margin 0 and 30 (~6 min)
  py tools/s6_bench.py tc41-5                # TC-41 step 5: node ids 0 and 6 refused, 1..5 accepted
  py tools/s6_bench.py tc43                  # TC-43: node re-provisioned with baseline 0, dropped + anomaly, reset-counter, accepted
  py tools/s6_bench.py tc44 --node-port COM4 --obs COM8   # TC-44 steps 1-2: GRACE_S=10 over 5 events, HEARTBEAT_S=60 over 10 intervals (~14 min)
  py tools/s6_bench.py tc45-3                # TC-45 step 3: odd-value valid-HMAC packets via the hook, configuration unchanged
  py tools/s6_bench.py tc73                  # TC-73 steps 1-2: 1000 forged + 100 replays, over the air and via the hook
  (hub runs: --hub COM3 --inj COM8 by default; the hub runs the bench build of HEAD, s5_build.py)

One log per run: test_logs/S6/<TC>_<sha7>.log (refuses an existing file, RULES 5). The tree must be clean (the log names
HEAD). Only the public test key (Appendix A) is used; key, Wi-Fi password and token never appear in the log (provision.mask).
The power cycle is a real one: the owner unplugs the board's USB cable, the driver sees the port disappear and come back.
"""
import argparse
import datetime
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import provision as pv  # noqa: E402

REPO = pv.REPO
SPRINT = "S6"
TOOL = "s6_bench.py"


def git(*args):
    return subprocess.run(["git"] + list(args), cwd=REPO, capture_output=True, text=True).stdout.strip()


def tree_dirty():
    return bool(git("status", "--porcelain", "--untracked-files=no"))


def tree_id(path):
    return git("rev-parse", "HEAD:" + path)[:8]


class Fail(Exception):
    pass


class EvLog(pv.Log):
    """provision.Log with the evidence header; keeps the text for the verdict."""

    def __init__(self, path, header):
        pv.Log.__init__(self, path)
        self.lines = []
        for k, v in header:
            self.raw("# %s=%s" % (k, v))

    def raw(self, text):
        print(text, flush=True)
        self.lines.append(text)
        if self.f:
            self.f.write(text + "\n")
            self.f.flush()

    def _w(self, tag, line):
        stamp = datetime.datetime.now().isoformat(timespec="milliseconds")
        self.raw("%s %s %s" % (stamp, tag, line))


def port_present(name):
    from serial.tools import list_ports
    return any(p.device.upper() == name.upper() for p in list_ports.comports())


def power_cycle(port, log, what, wait_gone_s=900, wait_back_s=120):
    """Owner unplugs and replugs the USB cable; the port must vanish (board unpowered) and come back."""
    port.close()
    log.note("OWNER ACTION NEEDED: unplug the USB cable of the %s (%s), count to 5, plug it back in" % (what, port.name))
    until = time.time() + wait_gone_s
    while port_present(port.name):
        if time.time() > until:
            raise Fail("setup: %s never disappeared (no power cycle seen in %d s)" % (port.name, wait_gone_s))
        time.sleep(0.2)
    t_gone = time.time()
    log.note("POWER %s gone (board unpowered)" % port.name)
    until = time.time() + wait_back_s
    while not port_present(port.name):
        if time.time() > until:
            raise Fail("setup: %s did not come back in %d s" % (port.name, wait_back_s))
        time.sleep(0.1)
    log.note("POWER %s back after %.1f s off" % (port.name, time.time() - t_gone))


def wait_awake(port, log, what, wait_s=600):
    """A provisioned C3 node in deep sleep has no USB port: ask the owner to wake it and wait for the port."""
    if port_present(port.name):
        return
    log.note("OWNER ACTION NEEDED: the %s is asleep (%s not present): tap its RESET button once" % (what, port.name))
    until = time.time() + wait_s
    while not port_present(port.name):
        if time.time() > until:
            raise Fail("setup: %s not present after %d s" % (port.name, wait_s))
        time.sleep(0.2)
    log.note("POWER %s present" % port.name)
    time.sleep(1.0)


def show_or_fail(port, log, step, wait=20):
    d = pv.show(port, wait, log)
    if d is None:
        raise Fail("%s: no prov show answer within %d s" % (step, wait))
    return d


def same(before, after, keys):
    return [k for k in keys if before.get(k) != after.get(k)]


def out_of_range(port, log, cmds, keys, checks):
    """Step 3: each command must answer ERR and leave every configuration value of show unchanged."""
    for line, label in cmds:
        before = show_or_fail(port, log, "step 3 (%s) before" % label)
        ans = pv.command(port, line)
        after = show_or_fail(port, log, "step 3 (%s) after" % label)
        changed = same(before, after, keys)
        ok = bool(ans) and ans.startswith("ERR") and not changed and after.get("restart_pending", "0") == "0"
        checks.append(ok)
        log.note("CHECK step3 %s answer=%s changed=%s -> %s" % (label, "ERR" if ans and ans.startswith("ERR") else (ans or "none"),
                                                                ",".join(changed) or "none", "ok" if ok else "FAIL"))


def finish(log, tc, checks, detail):
    verdict = "PASS" if checks and all(checks) else "FAIL"
    log.raw("VERDICT %s %s: %d checks, %d failed; %s" % (verdict, tc, len(checks), checks.count(False), detail))
    log.raw("# RESULT,%s,%s,%s" % (verdict, datetime.datetime.now().isoformat(timespec="milliseconds"), detail))
    return 0 if verdict == "PASS" else 1


def open_log(tc, port_name, equipment, firmware):
    if tree_dirty():
        raise pv.ProvError("tracked files have uncommitted changes: commit first, the log must name HEAD")
    sha = git("rev-parse", "--short=7", "HEAD")
    path = os.path.join(REPO, "test_logs", SPRINT, "%s_%s.log" % (tc, sha))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    header = [("tc", tc), ("sha", sha), ("date", datetime.datetime.now().isoformat(timespec="milliseconds")), ("tool", TOOL),
              ("mode", "evidence"), ("port", port_name), ("equipment", equipment), ("firmware", firmware),
              ("key", "public Appendix A test key only (secrets shown as <hidden>)")]
    return EvLog(path, header), path


# ---------------------------------------------------------------------------------------------------------------- TC-40
NODE_FIELDS = {"node": "1", "vest": "1", "settle": "50", "grace": "120", "hb": "600", "baseline": "2000", "key": pv.TEST_KEY_HEX}
NODE_KEYS = ("node", "vest", "key", "settle_ms", "grace_s", "heartbeat_s", "ceil")
NODE_BAD = [("prov node 0", "node_id 0"), ("prov node 6", "node_id 6"), ("prov vest 0", "vest_id 0"), ("prov vest 255", "vest_id 255"),
            ("prov settle 1001", "SETTLE_MS 1001"), ("prov grace 0", "GRACE_S 0"), ("prov grace 121", "GRACE_S 121"),
            ("prov hb 59", "HEARTBEAT_S 59"), ("prov hb 3601", "HEARTBEAT_S 3601"),
            ("prov key " + pv.TEST_KEY_HEX[:62], "key 31 bytes"), ("prov key " + pv.TEST_KEY_HEX + "20", "key 33 bytes")]


def write_all(port, log, role, fields, checks):
    for line in pv.plan_commands(role, fields):
        ans = pv.command(port, line)
        ok = bool(ans) and ans.startswith("OK")
        checks.append(ok)
        if not ok:
            raise Fail("step 1: %s answered %s" % (pv.mask(line), ans or "nothing"))


def tc40(a):
    fw = "node release build (no hooks, no FW line) of HEAD trees common=%s node_sense=%s, flashed with node_build.py + arduino-cli" % (
        tree_id("common"), tree_id("firmware/node_sense"))
    log, path = open_log("TC-40", a.port, "one ESP32-C3 node (foot type, nothing on the sensor pin), PC USB; SC-01 = tools/provision.py "
                         "functions; power cycle = USB cable unplugged by the owner (port seen gone and back)", fw)
    port = pv.Port(a.port, log)
    checks = []
    try:
        log.note("SETUP factory-reset CONFIRM so step 1 starts from an empty node")
        wait_awake(port, log, "node")
        show_or_fail(port, log, "setup")
        ans = pv.command(port, "factory-reset CONFIRM")
        if not ans or not ans.startswith("OK"):
            raise Fail("setup: factory-reset answered %s" % ans)
        time.sleep(3.0)
        port.close()
        empty = show_or_fail(port, log, "setup after reset")
        if empty.get("key") != "set" and empty.get("node") == "0":
            log.note("SETUP node empty (node=0, key not set)")
        else:
            raise Fail("setup: node not empty after factory-reset")

        log.note("STEP 1 write all fields (key last)")
        write_all(port, log, "node", NODE_FIELDS, checks)
        time.sleep(4.0)
        port.close()
        s1 = show_or_fail(port, log, "step 1 read-back")
        diffs = pv.check_show("node", s1, NODE_FIELDS)
        for d in diffs:
            log.note("MISMATCH step1 " + d)
        checks.append(not diffs and s1.get("run") == "active")
        log.note("CHECK step1 read-back after the restart: %s (run=%s)" % ("ok" if not diffs else "FAIL", s1.get("run")))

        log.note("STEP 2 power cycle and show")
        if not port_present(port.name):
            raise Fail("step 2: the node fell asleep before the power cycle (port gone)")
        power_cycle(port, log, "node")
        s2 = show_or_fail(port, log, "step 2", wait=30)
        fields2 = {k: v for k, v in NODE_FIELDS.items() if k != "baseline"}
        diffs = pv.check_show("node", s2, fields2)
        try:
            ctr = int(s2.get("counter", "-1"))
        except ValueError:
            ctr = -1
        base = int(NODE_FIELDS["baseline"])
        # after a power cycle the counter goes on from the stored block ceiling (FR-11): never below the baseline
        if ctr < base:
            diffs.append("counter %d is below the baseline %d" % (ctr, base))
        # A real power cycle is a cold boot: it advances the counter block in NVS before any packet (N-04). A wake from deep
        # sleep (the C3 USB port also disappears while asleep) resumes from RTC memory and writes nothing, so ceil would stay.
        c1, c2 = int(s1.get("ceil", "0")), int(s2.get("ceil", "0").split("(")[0] or 0)
        if not (c2 > c1 and ctr >= c1):
            diffs.append("no cold boot seen: ceil %d -> %d, counter %d (expected ceil above %d, counter >= %d)" % (c1, c2, ctr, c1, c1))
        else:
            log.note("COLD BOOT seen: counter block advanced ceil %d -> %d, counter %d" % (c1, c2, ctr))
        for d in diffs:
            log.note("MISMATCH step2 " + d)
        checks.append(not diffs)
        log.note("CHECK step2 values after the power cycle: %s (counter=%d >= baseline %d)" % ("ok" if not diffs else "FAIL", ctr, base))

        log.note("STEP 3 out-of-range values one at a time, show before and after")
        out_of_range(port, log, NODE_BAD, NODE_KEYS, checks)
        final = show_or_fail(port, log, "end")
        diffs = same(s2, final, NODE_KEYS)
        checks.append(not diffs)
        log.note("CHECK end: configuration equal to the one after the power cycle: %s" % ("ok" if not diffs else "FAIL " + ",".join(diffs)))
        rc = finish(log, "TC-40", checks, "all fields persist across a power cycle; %d out-of-range values each ERR, no change"
                    % len(NODE_BAD))
    except Fail as e:
        log.raw("VERDICT FAIL TC-40: %s" % e)
        log.raw("# RESULT,FAIL,%s,%s" % (datetime.datetime.now().isoformat(timespec="milliseconds"), e))
        rc = 1
    finally:
        port.close()
    print("log:", path)
    return rc


# ---------------------------------------------------------------------------------------------------------------- TC-41
HUB_FIELDS = {"vest": "1", "ssid": "ppe-bench", "pass": "bench-pass-1", "gw": "192.168.4.20:8080", "token": "bench-token-1",
              "hb": "600", "margin": "45", "key": pv.TEST_KEY_HEX}
HUB_KEYS = ("vest", "key", "ssid", "pass", "gw", "token", "hb_s", "margin_s")
HUB_BAD = [("prov vest 0", "vest_id 0"), ("prov vest 255", "vest_id 255"), ("prov hb 59", "HEARTBEAT_S 59"),
           ("prov hb 3601", "HEARTBEAT_S 3601"), ("prov margin 301", "OFFLINE_MARGIN_S 301"),
           ("prov gw 256.1.1.1:8080", "IP 256.1.1.1"), ("prov gw 192.168.1:8080", "IP with 3 parts"),
           ("prov gw 192.168.1.10", "IP without port"), ("prov gw 192.168.1.10:0", "port 0"),
           ("prov token", "empty token"), ("prov token   ", "token of blanks")]


def tc41(a):
    hub_id = "hub=%s common=%s" % (tree_id("firmware/hub"), tree_id("common"))
    fw = "hub release build (no hooks) of HEAD trees %s; the hub prints 'FW %s dirty=0 hooks=0' at boot" % (hub_id, hub_id)
    log, path = open_log("TC-41", a.port, "ESP32-S3 hub on the CH343 port (CDCOnBoot=default), PC USB; SC-01 = tools/provision.py "
                         "functions; power cycle = USB cable unplugged by the owner (port seen gone and back). Steps 1-3 only "
                         "(steps 4 and 5 are separate runs)", fw)
    port = pv.Port(a.port, log)
    checks = []
    try:
        before = show_or_fail(port, log, "setup")
        if before.get("provisioned") != "0":
            raise Fail("setup: the hub is already provisioned (factory-reset it first)")
        log.note("STEP 1 write all fields (key last; the hub restarts after the key, B-05c)")
        write_all(port, log, "hub", HUB_FIELDS, checks)
        time.sleep(2.0)
        port.close()
        s1 = show_or_fail(port, log, "step 1 read-back")
        diffs = pv.check_show("hub", s1, HUB_FIELDS)
        for d in diffs:
            log.note("MISMATCH step1 " + d)
        ok = not diffs and s1.get("provisioned") == "1" and s1.get("key_at_boot") == "1" and s1.get("running") == "1"
        checks.append(ok)
        log.note("CHECK step1 read-back after the restart: %s (provisioned=%s key_at_boot=%s running=%s)"
                 % ("ok" if ok else "FAIL", s1.get("provisioned"), s1.get("key_at_boot"), s1.get("running")))

        log.note("STEP 2 power cycle and show (the 'dump' of the test plan = prov show)")
        power_cycle(port, log, "hub")
        time.sleep(2.0)
        s2 = show_or_fail(port, log, "step 2", wait=30)
        diffs = pv.check_show("hub", s2, HUB_FIELDS)
        for d in diffs:
            log.note("MISMATCH step2 " + d)
        ok = not diffs and s2.get("key_at_boot") == "1" and s2.get("running") == "1"
        checks.append(ok)
        log.note("CHECK step2 values after the power cycle: %s" % ("ok" if ok else "FAIL"))
        fwline = [l for l in log.lines if "FW hub=" in l]
        ok = any(("FW %s dirty=0 hooks=0" % hub_id) in l for l in fwline)
        checks.append(ok)
        log.note("CHECK firmware line at boot is the HEAD release build: %s" % ("ok" if ok else "FAIL (seen: %s)" % (fwline[-1:] or "none")))

        log.note("STEP 3 out-of-range values, show before and after")
        out_of_range(port, log, HUB_BAD, HUB_KEYS, checks)
        final = show_or_fail(port, log, "end")
        diffs = same(s2, final, HUB_KEYS)
        checks.append(not diffs)
        log.note("CHECK end: configuration equal to the one after the power cycle: %s" % ("ok" if not diffs else "FAIL " + ",".join(diffs)))
        rc = finish(log, "TC-41", checks, "steps 1-3: all fields persist across a power cycle; %d out-of-range values each ERR, "
                    "no change; steps 4-5 not in this run" % len(HUB_BAD))
    except Fail as e:
        log.raw("VERDICT FAIL TC-41: %s" % e)
        log.raw("# RESULT,FAIL,%s,%s" % (datetime.datetime.now().isoformat(timespec="milliseconds"), e))
        rc = 1
    finally:
        port.close()
    print("log:", path)
    return rc


# ---------------------------------------------------------------------------------------------------- hub runs (bench build)
# The hub is the S3 bench build (hooks: dump, inject); the injector C3 (tools/injector) acts as the node (S5 decision D4).
# Capture through tools/logger.py; timing analysis is the S5 analyzer (s5_bench.analyze_offline, hub t_ms stamps).
INJ_MIN_SPACING_MS = 120            # tools/injector refuses a smaller spacing
HUB_EQUIPMENT = ("ESP32-S3 hub on COM3 (CH343, bench build with hooks), spare ESP32-C3 running tools/injector as the node "
                 "(EQ-06, D4); hub t_ms stamps for all timing; the real node on COM4 (node 1) may also be on air")


class HubRun:
    def __init__(self, tc, hub, inj, extra):
        import logger
        import s5_bench
        import inject
        self.s5, self.inject = s5_bench, inject
        if tree_dirty():
            raise pv.ProvError("tracked files have uncommitted changes: commit first, the log must name HEAD")
        fw = s5_bench.fw_check(hub)                       # stops the driver if the hub does not run the HEAD bench build
        self.sha = git("rev-parse", "--short=7", "HEAD")
        self.path = os.path.join(REPO, "test_logs", SPRINT, "%s_%s.log" % (tc, self.sha))
        if os.path.exists(self.path):
            raise pv.ProvError("%s exists: one run per log, the driver never appends" % self.path)
        header = ["tc=%s" % tc, "sha=%s" % self.sha, "date=%s" % datetime.datetime.now().isoformat(timespec="milliseconds"),
                  "tool=%s (capture through tools/logger.py)" % TOOL, "mode=evidence", "equipment=" + HUB_EQUIPMENT, fw,
                  "key=public Appendix A test key"] + extra
        self.tc = tc
        self.cap = logger.Capture(hub, 115200, self.path, header)
        self.inj = inject.InjectorLink(inj, 115200, copies=5, spacing_ms=500) if inj else None
        print("log:", self.path)
        time.sleep(0.5)

    def mark(self):
        return len(self.cap.lines)

    def wait(self, regex, since, timeout_s):
        return self.s5.wait_line(self.cap, regex, since, timeout_s)[0]

    def cmd(self, line, regex, timeout_s=4):
        m = self.mark()
        self.cap.send(line)
        return self.wait(regex, m, timeout_s)

    def dump(self):
        m = self.mark()
        self.cap.send("dump")
        if self.wait(r"^DUMP end", m, 6) is None:
            raise Fail("setup: no complete dump from the hub")
        lines = self.cap.lines[m:]
        snap = self.inject.parse_dump(lines)
        ev = [e for e in self.s5.events("\n".join(lines)) if e["kind"] == "dump"]
        snap["hub"] = ev[-1]["hub"] if ev else {}
        return snap

    def set_params(self, hb, margin):
        """FR-41 path: prov hb / prov margin (NVS), then prov restart; the dump must show the new OFFLINE timeout."""
        if not self.cmd("prov hb %d" % hb, r"^OK prov hb=%d" % hb) or not self.cmd("prov margin %d" % margin, r"^OK prov margin=%d" % margin):
            raise Fail("setup: prov hb/margin not accepted")
        if not self.cmd("prov restart", r"^HUB running=1", 25):
            raise Fail("setup: the hub did not come back running after prov restart")
        time.sleep(1.0)
        d = self.dump()
        h = d["hub"]
        if (h.get("heartbeat_s"), h.get("margin_s"), h.get("timeout_s")) != (hb, margin, 2 * hb + margin):
            raise Fail("setup: dump shows heartbeat_s=%s margin_s=%s offline_timeout_s=%s after the restart"
                       % (h.get("heartbeat_s"), h.get("margin_s"), h.get("timeout_s")))
        self.cap.note("CHECK provisioned HEARTBEAT_S=%d OFFLINE_MARGIN_S=%d -> dump offline_timeout_s=%d after the restart: ok"
                      % (hb, margin, 2 * hb + margin))
        return d

    def air(self, pkt, copies=5, spacing_ms=500, label="pkt"):
        self.inj.copies, self.inj.spacing = copies, spacing_ms
        self.cap.note("INJ %s copies=%d spacing_ms=%d hex=%s" % (label, copies, spacing_ms, pkt.hex()))
        ok = self.inj.send(pkt)
        if not ok:                                         # an injector refusal is a setup failure, never a result
            raise Fail("injector refused or did not finish %s (copies=%d spacing_ms=%d)" % (label, copies, spacing_ms))
        return ok

    def hook(self, pkt, label):
        """Through the hub serial hook 'inject <hex>' (same pipeline as a received advertisement)."""
        self.cap.note("HOOK %s hex=%s" % (label, pkt.hex()))
        line = self.cmd("inject %s" % pkt.hex(), r"^PPE_HOOK inject len=", 3)
        if line is None or "queued" not in line:
            time.sleep(0.2)
            line = self.cmd("inject %s" % pkt.hex(), r"^PPE_HOOK inject len=", 3)
            if line is None or "queued" not in line:
                raise Fail("hook inject of %s not queued: %s" % (label, line))

    def acc_lines(self, since, pairs=None):
        out = []
        for e in self.s5.events("\n".join(self.cap.lines[since:])):
            if e["kind"] == "acc" and (pairs is None or (e["node"], e["ctr"]) in pairs):
                out.append(e)
        return out

    def finish(self, checks, detail, verdict=None):
        if verdict is None:
            verdict = "PASS" if checks and all(checks) else "FAIL"
        if git("rev-parse", "--short=7", "HEAD") != self.sha:
            verdict, detail = "BLOCKED", "HEAD changed during the run: " + detail
        self.cap.note("VERDICT %s %s: %d checks, %d failed; %s" % (verdict, self.tc, len(checks), checks.count(False), detail))
        self.cap.note("# RESULT,%s,%s,%s" % (verdict, datetime.datetime.now().isoformat(timespec="milliseconds"), detail))
        time.sleep(0.3)
        self.cap.close()
        if self.inj:
            self.inj.s.close()
        print("VERDICT %s %s: %s" % (verdict, self.tc, detail))
        print("log:", self.path)
        return {"PASS": 0, "FAIL": 1}.get(verdict, 3)

    def abort(self, e):
        return self.finish([False], "setup failure, not a result: %s" % e, verdict="BLOCKED")


def tc41_4(a):
    """TC-41 step 4 (and TC-44 step 3, margin 0): HEARTBEAT_S=60 provisioned with margin 0, then margin 30; OFFLINE of a
    silent node measured from the hub t_ms of its last accepted packet to the NODE_OFFLINE message."""
    r = HubRun("TC-41-4", a.hub, a.inj, ["plan=prov hb 60 + prov margin 0 -> timeout 120 s, then prov margin 30 -> 150 s; "
                                        "window timeout..timeout+5 s (S5 analyzer); TC-44 step 3 criterion 120 s +/- 5 %"])
    checks, notes = [], []
    try:
        for margin in (0, 30):
            timeout_s = 120 + margin
            r.cap.note("STEP margin %d: provision HEARTBEAT_S=60 OFFLINE_MARGIN_S=%d" % (margin, margin))
            d = r.set_params(60, margin)
            ctr = d["n"].get(a.node, {}).get("last_counter", 0) + 100
            m = r.mark()
            r.cap.note("PARAM case=offline node=%d ctr=%d heartbeat_s=60 margin_s=%d timeout_s=%d" % (a.node, ctr, margin, timeout_s))
            r.air(r.inject.signed(a.node, ctr), label="node %d ctr %d" % (a.node, ctr))
            if r.wait(r"ACC .* node=%d ctr=%d " % (a.node, ctr), m, 8) is None:
                raise Fail("packet node %d ctr %d not accepted" % (a.node, ctr))
            r.cap.note("STEP the injector stops now: node %d is silent" % a.node)
            r.s5.idle_until(r.cap, time.monotonic() + timeout_s + 60, r"MSG msg_type=NODE_OFFLINE .* node_id=%d " % a.node, m,
                            "waiting for OFFLINE (margin %d)" % margin)
            time.sleep(0.5)
            v, msg = r.s5.analyze_offline("\n".join(r.cap.lines[m:]), a.node, ctr, timeout_s)
            r.cap.note("RESULT margin %d: %s %s" % (margin, v, msg))
            if v == "BLOCKED":
                raise Fail(msg)
            checks.append(v == "PASS")
            notes.append("margin %d: %s" % (margin, msg.split(" (")[0]))
            if margin == 0:
                ev = [e for e in r.s5.events("\n".join(r.cap.lines[m:])) if e["kind"] in ("acc", "off") and e["node"] == a.node]
                acc = [e for e in ev if e["kind"] == "acc" and e["ctr"] == ctr][0]
                off = [e for e in ev if e["kind"] == "off" and e["idx"] > acc["idx"]][0]
                dt = r.s5.diff_ms(off["t"], acc["t"]) / 1000.0
                ok44 = abs(dt - 120.0) <= 6.0
                r.cap.note("CHECK TC-44 step 3 (OFFLINE_MARGIN_S=0): OFFLINE after %.3f s, configured 120 s +/- 5 %% (114..126 s): %s"
                           % (dt, "ok" if ok44 else "FAIL"))
        return r.finish(checks, "; ".join(notes))
    except Fail as e:
        return r.abort(e)


def tc41_5(a):
    """TC-41 step 5: valid-HMAC packets from node ids 0x00 and 0x06 are dropped (drop_node), ids 1 to 5 accepted."""
    r = HubRun("TC-41-5", a.hub, a.inj, ["plan=over the air (injector), 3 copies each: node 0, node 6, nodes 1..5; "
                                        "pass = no ACC for 0 and 6 and drop_node rises, one ACC for each of 1..5"])
    checks = []
    try:
        d0 = r.dump()
        for node in (0, 6, 1, 2, 3, 4, 5):
            ctr = d0["n"].get(node, {}).get("last_counter", 0) + 10 if 1 <= node <= 5 else 50000
            m = r.mark()
            r.air(r.inject.signed(node, ctr), copies=3, spacing_ms=300, label="node %d ctr %d" % (node, ctr))
            acc = r.wait(r"ACC .* node=%d ctr=%d " % (node, ctr), m, 5)
            ok = (acc is None) if node in (0, 6) else (acc is not None)
            checks.append(ok)
            r.cap.note("CHECK node id %d: %s -> %s" % (node, "accepted" if acc else "not accepted", "ok" if ok else "FAIL"))
        time.sleep(1.0)
        d1 = r.dump()
        dn = d1["g"].get("drop_node", 0) - d0["g"].get("drop_node", 0)
        ok = dn >= 2
        checks.append(ok)
        r.cap.note("CHECK drop_node rose by %d (>= 2: at least one copy of node 0 and of node 6 reached the hub): %s" % (dn, "ok" if ok else "FAIL"))
        return r.finish(checks, "node ids 0 and 6 not accepted (drop_node +%d), ids 1..5 each accepted" % dn)
    except Fail as e:
        return r.abort(e)


def tc73(a):
    """TC-73 steps 1-2: 1000 random forged packets (valid format, vest 1, node 1..5, wrong HMAC) and 100 replays of valid
    packets, each set both over the air (injector, EQ-06) and through the hub inject hook (every packet reaches the
    pipeline, so the counters can be checked exactly). Pass = 0 accepted. Step 3 (TC-42 secret scan) is run separately."""
    r = HubRun("TC-73", a.hub, a.inj, ["plan=A over the air: 1000 forged (1 copy each) + 100 valid + 100 replays; "
                                      "B hub inject hook: the same sets with exact counter checks; pass = 0 accepted"])
    checks = []
    forged = [(lab, pkt) for lab, pkt, _ in r.inject.forged_cases(1000)]
    pairs_f = set((pkt[6], int.from_bytes(pkt[9:13], "little")) for _, pkt in forged)
    try:
        for path in ("air", "hook"):
            # injector limits: copies 1..50, spacing >= 120 ms (tools/injector). Forged: 1 copy each; valid and replays:
            # 3 copies each so the scanner catches every packet of the set to replay.
            send = (lambda p, l: r.air(p, copies=1, spacing_ms=INJ_MIN_SPACING_MS, label=l)) if path == "air" else r.hook
            send3 = (lambda p, l: r.air(p, copies=3, spacing_ms=INJ_MIN_SPACING_MS, label=l)) if path == "air" else r.hook
            # forged
            d0 = r.dump()
            m = r.mark()
            r.cap.note("STEP %s: 1000 forged packets" % path)
            for i, (lab, pkt) in enumerate(forged):
                send(pkt, "%s %s" % (path, lab))
                if path == "hook" and i % 20 == 19:
                    time.sleep(0.1)
            time.sleep(1.5)
            d1 = r.dump()
            acc = r.acc_lines(m, pairs_f)
            hf = sum(d1["n"][i]["hmac_fail"] - d0["n"][i]["hmac_fail"] for i in d1["n"])
            acc_n = sum(d1["n"][i]["accepted"] - d0["n"][i]["accepted"] for i in d1["n"])
            other = r.acc_lines(m)
            ok = not acc and (hf == 1000 if path == "hook" else hf >= 1)
            checks.append(ok)
            r.cap.note("CHECK %s forged: ACC of a forged packet %d, hmac_fail +%d%s, accepted +%d (all ACC lines in the window: %s): %s"
                       % (path, len(acc), hf, " (must be exactly 1000)" if path == "hook" else " (copies the scanner caught)", acc_n,
                          ["node %d ctr %d" % (e["node"], e["ctr"]) for e in other] or "none", "ok" if ok else "FAIL"))
            # 100 valid packets, then the same 100 again (replays)
            base = {n: d1["n"][n]["last_counter"] + 1000 for n in (2, 3, 4, 5)}
            valid = [(n, base[n] + k) for k in range(25) for n in (2, 3, 4, 5)]
            m = r.mark()
            r.cap.note("STEP %s: 100 valid packets (nodes 2..5, 25 each)" % path)
            for n, c in valid:
                send3(r.inject.signed(n, c), "%s valid n%d c%d" % (path, n, c))
            time.sleep(1.5)
            d2 = r.dump()
            got = r.acc_lines(m, set(valid))
            r.cap.note("CHECK %s valid: %d of 100 accepted (the set to replay)" % (path, len(got)))
            if len(got) != 100:
                raise Fail("%s: only %d of the 100 valid packets were accepted, so the replay set is incomplete" % (path, len(got)))
            m = r.mark()
            r.cap.note("STEP %s: 100 replays of the same packets" % path)
            for n, c in valid:
                send3(r.inject.signed(n, c), "%s replay n%d c%d" % (path, n, c))
            time.sleep(1.5)
            d3 = r.dump()
            acc = r.acc_lines(m, set(valid))
            rp = sum(d3["n"][i]["replay"] + d3["n"][i]["dup"] - d2["n"][i]["replay"] - d2["n"][i]["dup"] for i in (2, 3, 4, 5))
            ok = not acc and (rp == 100 if path == "hook" else rp >= 1)
            checks.append(ok)
            r.cap.note("CHECK %s replays: ACC of a replayed packet %d, replay+dup +%d%s: %s"
                       % (path, len(acc), rp, " (must be exactly 100)" if path == "hook" else "", "ok" if ok else "FAIL"))
        return r.finish(checks, "1000 forged and 100 replays over the air and through the hook: 0 accepted (TC-42 scan separate)")
    except Fail as e:
        return r.abort(e)

class CapLog:
    """provision.Log interface writing into the hub capture (one log for both boards); the key is already masked by Port."""

    def __init__(self, cap, tag):
        self.cap, self.tag = cap, tag

    def out(self, line):
        self.cap.note("%s > %s" % (self.tag, line))

    def inp(self, line):
        self.cap.note("%s < %s" % (self.tag, line))

    def note(self, line):
        self.cap.note("%s # %s" % (self.tag, line))


def tc43(a):
    """TC-43: the real node is re-provisioned with baseline 0 (a replaced node), the hub drops its packets and flags the
    counter anomaly until reset-counter <node> is run, then accepts the next packet and reports COUNTER_RESET."""
    r = HubRun("TC-43", a.hub, a.inj, ["node port=%s (ESP32-C3, node %d, release build), plan=prov baseline 0 + grace 10 + hb 60 "
                                     "-> packets 1, 2, ... every 60 s; hub last_counter of the node is high from earlier runs"
                                     % (a.node_port, a.node)])
    checks = []
    node = a.node
    nlog = CapLog(r.cap, "NODE")
    port = pv.Port(a.node_port, nlog)
    try:
        d0 = r.dump()
        last = d0["n"].get(node, {}).get("last_counter", 0)
        if last < 1000:
            # The old node's history: one valid packet of node 1 with a high counter, sent by the injector (D4)
            old = last + 100000
            r.cap.note("SETUP the hub's last_counter for node %d is %d: the injector sends the old node's last packet (ctr %d)" % (node, last, old))
            m0 = r.mark()
            r.air(r.inject.signed(node, old), copies=3, spacing_ms=300, label="old node %d ctr %d" % (node, old))
            if r.wait(r"ACC .* node=%d ctr=%d " % (node, old), m0, 5) is None:
                raise Fail("the old node's packet ctr %d was not accepted" % old)
            time.sleep(1.0)
            d0 = r.dump()
            last = d0["n"][node]["last_counter"]
        r.cap.note("SETUP hub last_counter node %d = %d" % (node, last))
        if not port_present(a.node_port):
            nlog.note("OWNER ACTION NEEDED: the node is asleep (%s not present): tap its RESET button once" % a.node_port)
            print(">>> OWNER ACTION NEEDED: tap RESET on the node (%s)" % a.node_port, flush=True)
            until = time.time() + 600
            while not port_present(a.node_port):
                if time.time() > until:
                    raise Fail("node port not present after 600 s")
                time.sleep(0.2)
            time.sleep(1.0)
        if pv.show(port, 20, nlog) is None:
            raise Fail("no prov show from the node")
        r.cap.note("STEP 1 re-provision the node with baseline 0 (grace 10 s, heartbeat 60 s)")
        fields = {"grace": "10", "hb": "60", "baseline": "0"}
        for line in pv.plan_commands("node", fields):
            ans = pv.command(port, line)
            if not ans or not ans.startswith("OK"):
                raise Fail("node: %s answered %s" % (line, ans))
        m1 = r.mark()
        time.sleep(4.0)
        port.close()
        s = pv.show(port, 20, nlog)
        if s is None:
            raise Fail("no prov show after the node restart")
        diffs = pv.check_show("node", s, fields)
        checks.append(not diffs)
        r.cap.note("CHECK node restarted with counter %s (baseline 0): %s" % (s.get("counter"), "ok" if not diffs else "FAIL " + "; ".join(diffs)))
        port.close()                                       # free the node port; the node now runs on its own
        r.cap.note("STEP 2 wait for the node's packets: dropped, anomaly flagged")
        an = r.s5.idle_until(r.cap, time.monotonic() + 150, r"^ANOMALY .* node=%d " % node, m1, "waiting for the anomaly flag")[0]
        acc = r.acc_lines(m1)
        acc_n = [e for e in acc if e["node"] == node]
        ok = an is not None and not acc_n
        checks.append(ok)
        r.cap.note("CHECK step 2: anomaly line %s, ACC of node %d before reset-counter %d: %s"
                   % ("seen" if an else "MISSING", node, len(acc_n), "ok" if ok else "FAIL"))
        d1 = r.dump()
        rp = d1["n"][node]["replay"] - d0["n"][node]["replay"]
        lc = d1["n"][node]["last_counter"]
        ok = rp >= 1 and lc == last
        checks.append(ok)
        r.cap.note("CHECK step 2 dump: replay +%d, last_counter %d (unchanged %d): %s" % (rp, lc, last, "ok" if ok else "FAIL"))
        r.cap.note("STEP 3 reset-counter %d" % node)
        m3 = r.mark()
        line = r.cmd("reset-counter %d" % node, r"^(OK|ERR) reset-counter", 4)
        msg = r.wait(r"MSG msg_type=COUNTER_RESET vest_id=1 scope=node node_id=%d " % node, m3, 4)
        ok = bool(line) and line.startswith("OK") and msg is not None
        checks.append(ok)
        r.cap.note("CHECK step 3: %s, COUNTER_RESET %s: %s" % (line, "reported" if msg else "MISSING", "ok" if ok else "FAIL"))
        d2 = r.dump()
        # The node sends every packet as several copies 500 ms apart: a copy can be accepted right after the command,
        # so last_counter is 0 or the counter of a packet of this node accepted after reset-counter (A-84).
        after = [e["ctr"] for e in r.acc_lines(m3) if e["node"] == node]
        lc2 = d2["n"][node]["last_counter"]
        ok = lc2 == 0 or (after and lc2 == max(after))
        checks.append(ok)
        r.cap.note("CHECK dump after reset-counter: last_counter %d (0, or the last counter accepted after the command: %s): %s"
                   % (lc2, after or "none", "ok" if ok else "FAIL"))
        r.cap.note("STEP 4 the next packet of the node must be accepted")
        m4 = r.mark()
        acc = r.s5.idle_until(r.cap, time.monotonic() + 150, r"ACC .* node=%d " % node, m4, "waiting for the next packet")[0]
        checks.append(acc is not None)
        r.cap.note("CHECK step 4: next packet %s: %s" % (acc or "not accepted", "ok" if acc else "FAIL"))
        return r.finish(checks, "replaced node (baseline 0) dropped and flagged until reset-counter %d, then accepted; COUNTER_RESET reported" % node)
    except Fail as e:
        port.close()
        return r.abort(e)

def tc45_3(a):
    """TC-45 step 3: valid-HMAC packets with odd field values (and payloads that spell serial commands) change no
    configuration. Through the hub inject hook, which feeds the same queue as the scan callback, so every packet reaches
    the pipeline. Before and after: the full 'prov show' line and the dump timing values must be identical, and the hub
    must not restart."""
    r = HubRun("TC-45-3", a.hub, None, ["plan=hub inject hook: odd flags, battery, state, vest and node values with a valid "
                                        "HMAC, plus advertisements carrying command text; pass = prov show and dump "
                                        "heartbeat_s/margin_s/timeout_s unchanged, no restart"])
    checks = []
    gv = r.inject.gv
    try:
        show0 = r.cmd("prov show", r"^PROV role=hub", 4)
        d0 = r.dump()
        if show0 is None:
            raise Fail("setup: no prov show from the hub")
        base = {n: d0["n"].get(n, {}).get("last_counter", 0) + 2000 for n in (2, 3, 4, 5)}
        k = [0]

        def nxt(n):
            k[0] += 1
            return base[n] + k[0]
        cases = []
        for fl in (0x63, 0x7F, 0x40, 0x70, 0x6C, 0x7C):                 # reserved bits, every flag, heartbeat, BOOT, LOW_BATT+FAULT
            cases.append(("flags 0x%02X" % fl, gv.adv(gv.payload(fl, 1, 2, 1, 90, nxt(2)))))
        for b in (0, 100, 101, 200, 254, 255):
            cases.append(("battery %d" % b, gv.adv(gv.payload(0x60, 1, 3, 0, b, nxt(3)))))
        for st in (2, 0x7F, 0x80, 0xFF):
            cases.append(("state 0x%02X" % st, gv.adv(gv.payload(0x60, 1, 4, st, 90, nxt(4)))))
        for v in (0, 2, 7, 255):
            cases.append(("vest %d" % v, gv.adv(gv.payload(0x60, v, 5, 1, 90, nxt(5)))))
        for n in (0, 6, 0x7F, 0xFF):
            cases.append(("node %d" % n, gv.adv(gv.payload(0x60, 1, n, 1, 90, 1000))))
        for text in (b"prov hb 3600", b"prov margin 300", b"prov vest 7", b"factory-reset CONFIRM", b"reset-counter all"):
            cases.append(("command text '%s'" % text.decode(), (bytes([0x14, 0xFF, 0xFF, 0xFF]) + text)[:31]))
        r.cap.note("STEP %d packets through the hook" % len(cases))
        m = r.mark()
        for lab, pkt in cases:
            r.hook(pkt, lab)
            time.sleep(0.15)
        time.sleep(1.5)
        m_end = r.mark()                                   # the packet window ends here; the dump below prints its own FW line
        show1 = r.cmd("prov show", r"^PROV role=hub", 4)
        d1 = r.dump()
        ok = show1 is not None and show1.split("|")[-1].strip() == show0.split("|")[-1].strip()
        checks.append(ok)
        r.cap.note("CHECK prov show identical before and after: %s" % ("ok" if ok else "FAIL"))
        keys = ("heartbeat_s", "margin_s", "timeout_s")
        t0, t1 = [tuple(d["hub"].get(x) for x in keys) for d in (d0, d1)]
        ok = t0 == t1 and None not in t0
        checks.append(ok)
        r.cap.note("CHECK dump heartbeat_s/margin_s/timeout_s %s -> %s: %s" % (t0, t1, "ok" if ok else "FAIL"))
        boots = [l for l in r.cap.lines[m:m_end] if re.search(r"(^|\| )(BOOT |FW hub=|HUB running=)", l)]
        tms = [int(x) for x in re.findall(r"DUMP begin t_ms=(\d+)", "\n".join(r.cap.lines))]
        ok = not boots and len(tms) >= 2 and tms[-1] > tms[-2]
        checks.append(ok)
        r.cap.note("CHECK no restart: boot lines in the packet window %d, hub uptime t_ms %s -> %s (must grow): %s"
                   % (len(boots), tms[-2] if len(tms) > 1 else "?", tms[-1] if tms else "?", "ok" if ok else "FAIL"))
        acc = r.acc_lines(m)
        g = {x: d1["g"].get(x, 0) - d0["g"].get(x, 0) for x in ("rx_total", "drop_len", "drop_vest", "drop_node", "drop_state")}
        r.cap.note("INFO accepted %d (odd flags/battery are valid data), counter deltas %s" % (len(acc), g))
        return r.finish(checks, "%d valid-HMAC odd-value and command-text packets: configuration unchanged, no restart" % len(cases))
    except Fail as e:
        return r.abort(e)


TC44_PLAN = [(4, "sleep off"), (5, "adc 2000"), (25, "adc 50"), (45, "adc 2000"), (65, "adc 50"), (85, "adc 2000"), (105, "adc 50"),
             (120, "sleep on")]
TC44_SECONDS = 830          # 5 events + boot event by ~117 s, then 11 heartbeats 60 s apart (~180..780 s), 10 s silence, margin


def tc44_judge(path, node, grace_s, hb_s, n_events, n_gaps):
    """GRACE_S from the node's own marks (GRACE_START -> COPY0 of the event, node clock), HEARTBEAT_S from the observer
    (first PDU to first PDU of consecutive heartbeats, observer clock). Each must be the configured value +/- 5 %."""
    import observe as ob
    out, checks = [], []
    txt = open(path, encoding="utf-8").read().splitlines()
    gstart, graces = None, []
    for ln in txt:
        m = ob.GRACE_MARK.search(ln)
        if m:
            gstart = int(m.group(1)); continue
        if "MARK GRACE_CANCEL" in ln:
            gstart = None; continue
        m = ob.NODE_MARK.search(ln)
        if m and int(m.group(1)) == 0:
            if gstart is not None:
                graces.append(((int(m.group(2)) - gstart) & 0xFFFFFFFF) / 1e6)
            gstart = None
    lo, hi = grace_s * 0.95, grace_s * 1.05
    for i, g in enumerate(graces, 1):
        out.append("GRACE event %d: first copy %.3f s after the grace start (node clock), %g s +/- 5 %% = %.2f..%.2f s: %s"
                   % (i, g, grace_s, lo, hi, "ok" if lo <= g <= hi else "FAIL"))
    ok = len(graces) >= n_events and all(lo <= g <= hi for g in graces)
    checks.append(ok)
    out.append("CHECK step 1 GRACE_S=%d: %d events measured (need >= %d), all in range: %s" % (grace_s, len(graces), n_events, "ok" if ok else "FAIL"))
    pk, _end, lost = ob.parse(path)
    pdus = [q for q in pk if q[1] == 21 and q[4].startswith("14ffffff") and bytes.fromhex(q[4])[6] == node]
    tx = ob.transmissions(pdus, 200000)
    hb = [bs[0][0][0] for h, bs in tx if not ob.dec(h)["event"]]
    ev = [h for h, bs in tx if ob.dec(h)["event"]]
    gaps = [(hb[j] - hb[j - 1]) / 1e6 for j in range(1, len(hb))]
    lo, hi = hb_s * 0.95, hb_s * 1.05
    for j, g in enumerate(gaps, 1):
        out.append("HEARTBEAT interval %d: %.3f s (observer clock), %g s +/- 5 %% = %.1f..%.1f s: %s" % (j, g, hb_s, lo, hi, "ok" if lo <= g <= hi else "FAIL"))
    ok = len(gaps) >= n_gaps and all(lo <= g <= hi for g in gaps) and not lost
    checks.append(ok)
    out.append("CHECK step 2 HEARTBEAT_S=%d: %d intervals measured on air (need >= %d), observer lost=%d, all in range: %s"
               % (hb_s, len(gaps), n_gaps, lost, "ok" if ok else "FAIL"))
    out.append("INFO on air from node %d: %d event transmissions, %d heartbeats" % (node, len(ev), len(hb)))
    return checks, out


def tc44(a):
    """TC-44 steps 1-2: node provisioned with GRACE_S=10 and HEARTBEAT_S=60 (prov, NVS; no set-grace / set-hb hook). The
    hook build is reset by RTS inside an observer capture (observe.py), worn/not-worn changes are driven with the adc hook,
    then the node sleeps and sends heartbeats. Step 3 (OFFLINE_MARGIN_S=0) is measured in TC-41-4_d3fd1a2.log."""
    import tempfile
    if tree_dirty():
        raise pv.ProvError("tracked files have uncommitted changes: commit first, the log must name HEAD")
    sha = git("rev-parse", "--short=7", "HEAD")
    path = os.path.join(REPO, "test_logs", SPRINT, "TC-44_%s.log" % sha)
    if os.path.exists(path):
        raise pv.ProvError("%s exists: one run per log, the driver never appends" % path)
    log = pv.Log(None)
    port = pv.Port(a.node_port, log)
    s = pv.show(port, 90, log)
    # keep the node awake until the capture's RTS reset (that cold boot turns sleep back on; the plan handles sleep itself)
    awake = pv.command(port, "sleep off") if s is not None else None
    port.close()
    if s is None:
        raise pv.ProvError("no prov show from the node on %s (tap RESET if it sleeps)" % a.node_port)
    if not awake or not awake.startswith("OK sleep off"):
        raise pv.ProvError("the node did not confirm 'sleep off' (%s): the capture's reset needs its port" % awake)
    time.sleep(2.0)
    if not port_present(a.node_port):
        raise pv.ProvError("the node port %s vanished after 'sleep off'" % a.node_port)
    if (s.get("grace_s"), s.get("heartbeat_s"), s.get("node")) != (str(a.grace), str(a.hb), str(a.node)):
        raise pv.ProvError("the node is provisioned grace_s=%s heartbeat_s=%s node=%s, the run needs %d / %d / %d"
                           % (s.get("grace_s"), s.get("heartbeat_s"), s.get("node"), a.grace, a.hb, a.node))
    plan = os.path.join(tempfile.mkdtemp(), "tc44_plan.txt")
    with open(plan, "w", newline="\n") as f:
        f.write("".join("%g %s\n" % tc for tc in TC44_PLAN))
    hdr = ["sprint=S6 driver=%s tc44" % TOOL, "key=public Appendix A test key",
           "setup=node %s provisioned with prov (show before the run: grace_s=%s heartbeat_s=%s node=%s); no set grace/hb hook in the plan"
           % (a.node_port, s.get("grace_s"), s.get("heartbeat_s"), s.get("node")),
           "equipment=ESP32-C3 node (hook build, foot) on %s, ESP32-C3 observer (tools/observer, EQ-02 stand-in P10) on %s" % (a.node_port, a.obs),
           "pass=GRACE_S %d s +/- 5 %% over >= 5 events (node marks); HEARTBEAT_S %d s +/- 5 %% over >= 10 intervals (observer)" % (a.grace, a.hb)]
    cmd = [sys.executable, os.path.join(HERE, "observe.py"), "capture", "--port", a.obs, "--tc", "TC-44", "--log", path,
           "--seconds", str(TC44_SECONDS), "--node", a.node_port, "--node-plan", plan, "--node-reset", "--wake-wait", "5"]
    for h in hdr:
        cmd += ["--header", h]
    print("capture %d s (~%d min), log %s" % (TC44_SECONDS, TC44_SECONDS // 60 + 1, path), flush=True)
    rc = subprocess.call(cmd, cwd=REPO)
    if rc != 0 or not os.path.exists(path):
        print("s6_bench.py: the capture ended with rc=%d: a failed setup, not a result" % rc, file=sys.stderr)
        return 3
    checks, out = tc44_judge(path, a.node, a.grace, a.hb, 5, 10)
    whole = open(path, encoding="utf-8").read()
    for bad in ("OBSERVER STALLED", "NODE RESET FAILED", "FIRMWARE MISMATCH", "NODETX FAILED", BOOT_LOST):
        if bad in whole:
            checks.append(False)
            out.append("FINDING the capture reports: %s" % bad)
    verdict = "PASS" if checks and all(checks) else "FAIL"
    if git("rev-parse", "--short=7", "HEAD") != sha:
        verdict = "BLOCKED"
    detail = "GRACE_S=%d and HEARTBEAT_S=%d measured at the configured value +/- 5 %% (step 3 in TC-41-4_d3fd1a2.log)" % (a.grace, a.hb)
    out.append("VERDICT %s TC-44: %d checks, %d failed; %s" % (verdict, len(checks), checks.count(False), detail))
    out.append("# RESULT,%s,%s,%s" % (verdict, datetime.datetime.now().isoformat(timespec="milliseconds"), detail))
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for ln in out:
            f.write(ln + "\n")
            print(ln)
    return {"PASS": 0, "FAIL": 1}.get(verdict, 3)


TC46N_CONFIRM_T = 140
TC46N_PLAN = [(4, "sleep off"), (8, "prov show"), (10, "factory-reset"), (12, "factory-reset confirm"), (14, "prov show"),
              (TC46N_CONFIRM_T, "factory-reset CONFIRM"), (TC46N_CONFIRM_T + 8, "prov show")]
TC46N_QUIET_S = 600
TC46N_SECONDS = TC46N_CONFIRM_T + 10 + TC46N_QUIET_S + 15


def tc46_node_judge(path, node):
    """Step 1: 'factory-reset' and 'factory-reset confirm' are refused, prov show identical, the node keeps transmitting.
    Step 2: 'factory-reset CONFIRM' answers OK, prov show after the restart has no identity and no key, and the observer
    sees 0 kit packets (21 bytes, 14ffffff) for >= 600 s after it."""
    import observe as ob
    out, checks = [], []
    lines = open(path, encoding="utf-8").read().splitlines()

    def ts(ln):
        try:
            return datetime.datetime.fromisoformat(ln.split(" | ", 1)[0]).timestamp()
        except ValueError:
            return None
    shows, answers, confirm_i = [], [], None
    for i, ln in enumerate(lines):
        if " | NODE PROV role=node" in ln:
            shows.append((i, pv.parse_show(ln.split(" | NODE ", 1)[1])))
        elif " | NODE OK factory-reset" in ln or " | NODE ERR " in ln:
            answers.append((i, ln.split(" | NODE ", 1)[1]))
            if " | NODE OK factory-reset" in ln and confirm_i is None:
                confirm_i = i
    out.append("ANSWERS %s" % [x for _, x in answers])
    refused = [x for _, x in answers if x.startswith("ERR")]
    pre = [sh for i, sh in shows if confirm_i is None or i < confirm_i]
    keys = ("node", "vest", "key", "settle_ms", "grace_s", "heartbeat_s", "cfg_ok", "run")
    same_show = len(pre) >= 2 and all(pre[0].get(k) == pre[-1].get(k) for k in keys) and pre[0].get("key") == "set"
    ok = len(refused) >= 2 and same_show
    checks.append(ok)
    out.append("CHECK step 1: refused without CONFIRM %d of 2, prov show before %s / after %s identical: %s"
               % (len(refused), {k: pre[0].get(k) for k in keys} if pre else None,
                  {k: pre[-1].get(k) for k in keys} if pre else None, "ok" if ok else "FAIL"))
    kit = []
    for i, ln in enumerate(lines):
        m = ob.PKT.search(ln)
        if m and int(m.group(3)) == 21 and m.group(6).startswith("14ffffff"):
            kit.append((i, ts(ln), bytes.fromhex(m.group(6))))
    t_refuse = ts(lines[answers[0][0]]) if answers else None
    t_conf = ts(lines[confirm_i]) if confirm_i is not None else None
    between = [k for k in kit if t_refuse and t_conf and t_refuse < k[1] < t_conf and k[2][6] == node]
    ok = len(between) >= 1
    checks.append(ok)
    out.append("CHECK step 1: node %d keeps transmitting after the refused commands: %d PDUs on air before CONFIRM: %s"
               % (node, len(between), "ok" if ok else "FAIL"))
    post = [sh for i, sh in shows if confirm_i is not None and i > confirm_i]
    ok = confirm_i is not None and bool(post) and post[-1].get("key") == "not" and post[-1].get("run") == "unprovisioned"
    checks.append(ok)
    out.append("CHECK step 2: CONFIRM answered OK %s, prov show after: %s: %s"
               % (confirm_i is not None, {k: post[-1].get(k) for k in keys} if post else None, "ok" if ok else "FAIL"))
    end_t = ts(lines[-1])
    after = [k for k in kit if t_conf and k[1] > t_conf + 2]
    window = (end_t - t_conf) if (t_conf and end_t) else 0
    ok = t_conf is not None and not after and window >= TC46N_QUIET_S
    checks.append(ok)
    out.append("CHECK step 2: kit packets on air after CONFIRM %d over %.0f s (need 0 over >= %d s): %s"
               % (len(after), window, TC46N_QUIET_S, "ok" if ok else "FAIL"))
    return checks, out


def tc46_node(a):
    """TC-46 steps 1-2, node half: observer capture (observe.py) with the node commands in the plan."""
    import tempfile
    if tree_dirty():
        raise pv.ProvError("tracked files have uncommitted changes: commit first, the log must name HEAD")
    sha = git("rev-parse", "--short=7", "HEAD")
    path = os.path.join(REPO, "test_logs", SPRINT, "TC-46-node_%s.log" % sha)
    if os.path.exists(path):
        raise pv.ProvError("%s exists: one run per log, the driver never appends" % path)
    log = pv.Log(None)
    until = time.time() + 150                              # a sleeping node has no port: wait for its next heartbeat wake
    while not port_present(a.node_port):
        if time.time() > until:
            raise pv.ProvError("node port %s not present for 150 s (tap RESET on the node)" % a.node_port)
        time.sleep(0.1)
    port = pv.Port(a.node_port, log)
    s = pv.show(port, 90, log)
    awake = pv.command(port, "sleep off") if s is not None else None
    port.close()
    if s is None or s.get("key") != "set" or s.get("run") != "active":
        raise pv.ProvError("the node must be provisioned and active before TC-46 (prov show: %s)" % s)
    if not awake or not awake.startswith("OK sleep off"):
        raise pv.ProvError("the node did not confirm 'sleep off' (%s)" % awake)
    time.sleep(2.0)
    plan = os.path.join(tempfile.mkdtemp(), "tc46n_plan.txt")
    with open(plan, "w", newline="\n") as f:
        f.write("".join("%g %s\n" % tc for tc in TC46N_PLAN))
    hdr = ["sprint=S6 driver=%s tc46-node" % TOOL, "key=public Appendix A test key",
           "setup=node %s provisioned node=%s vest=%s grace_s=%s heartbeat_s=%s (prov show before the run)"
           % (a.node_port, s.get("node"), s.get("vest"), s.get("grace_s"), s.get("heartbeat_s")),
           "equipment=ESP32-C3 node (hook build, foot) on %s, ESP32-C3 observer (tools/observer) on %s; hub not advertising"
           % (a.node_port, a.obs),
           "pass=step 1 'factory-reset' and 'factory-reset confirm' refused, prov show unchanged, node still on air; step 2 "
           "'factory-reset CONFIRM' OK, prov show unprovisioned, 0 kit packets for >= %d s" % TC46N_QUIET_S]
    cmd = [sys.executable, os.path.join(HERE, "observe.py"), "capture", "--port", a.obs, "--tc", "TC-46", "--log", path,
           "--seconds", str(TC46N_SECONDS), "--node", a.node_port, "--node-plan", plan, "--node-reset", "--wake-wait", "5"]
    for h in hdr:
        cmd += ["--header", h]
    print("capture %d s (~%d min), log %s" % (TC46N_SECONDS, TC46N_SECONDS // 60 + 1, path), flush=True)
    rc = subprocess.call(cmd, cwd=REPO)
    if rc != 0 or not os.path.exists(path):
        print("s6_bench.py: the capture ended with rc=%d: a failed setup, not a result" % rc, file=sys.stderr)
        return 3
    checks, out = tc46_node_judge(path, int(s.get("node")))
    whole = open(path, encoding="utf-8").read()
    for bad in ("OBSERVER STALLED", "NODE RESET FAILED", "FIRMWARE MISMATCH", "NODETX FAILED", BOOT_LOST):
        if bad in whole:
            checks.append(False)
            out.append("FINDING the capture reports: %s" % bad)
    verdict = "PASS" if checks and all(checks) else "FAIL"
    if git("rev-parse", "--short=7", "HEAD") != sha:
        verdict = "BLOCKED"
    detail = "node factory reset: refused without CONFIRM, CONFIRM erases and the node stays silent (hub half separate)"
    out.append("VERDICT %s TC-46-node: %d checks, %d failed; %s" % (verdict, len(checks), checks.count(False), detail))
    out.append("# RESULT,%s,%s,%s" % (verdict, datetime.datetime.now().isoformat(timespec="milliseconds"), detail))
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for ln in out:
            f.write(ln + "\n")
            print(ln)
    return {"PASS": 0, "FAIL": 1}.get(verdict, 3)


def tc46_hub(a):
    """TC-46 steps 1 and 3, hub half: 'factory-reset' without CONFIRM changes nothing; 'factory-reset CONFIRM' answers OK,
    the hub restarts into B-04 (HUB_FAULT NO_KEY), the edge recorder on the motor pin (D8) sees the KEY_FAULT pattern, and
    prov show / dump show the key, Wi-Fi, parameters and the registry erased."""
    import logger
    import s5_motor as mo
    r = HubRun("TC-46-hub", a.hub, None, ["recorder=%s (ESP32-C3 tools/edge_recorder, D8: GPIO 4 <- hub GPIO 5 motor pin, GND common)" % a.rec,
                                         "plan=factory-reset (refused, nothing changes), then factory-reset CONFIRM: NO_KEY, KEY_FAULT "
                                         "pattern on the motor pin, prov show and dump erased"])
    rec = logger.Capture(a.rec, 115200, r.path, None)
    checks = []
    keys = ("vest", "key", "ssid", "pass", "gw", "token", "hb_s", "margin_s")
    try:
        time.sleep(0.5)
        rec.send("PING")
        if not rec.wait_for(lambda l: l.strip() == "PONG", 3):
            raise Fail("setup: the recorder does not answer PING")
        show0 = pv.parse_show((r.cmd("prov show", r"^PROV role=hub", 4) or "").split(" | ")[-1])
        d0 = r.dump()
        if not show0 or show0.get("key") != "set":
            raise Fail("setup: the hub must be provisioned before TC-46 (prov show: %s)" % show0)
        lc0 = {n: d0["n"][n]["last_counter"] for n in d0["n"]}
        if not any(lc0.values()):
            raise Fail("setup: every last_counter is already 0, the erase could not be seen")
        r.cap.note("STEP 1 factory-reset without CONFIRM")
        ans = r.cmd("factory-reset", r"^(OK|ERR) ", 3)
        show1 = pv.parse_show((r.cmd("prov show", r"^PROV role=hub", 4) or "").split(" | ")[-1])
        d1 = r.dump()
        lc1 = {n: d1["n"][n]["last_counter"] for n in d1["n"]}
        same = bool(show1) and all(show0.get(k) == show1.get(k) for k in keys) and lc0 == lc1 and \
            all(d0["hub"].get(k) == d1["hub"].get(k) for k in ("heartbeat_s", "margin_s", "timeout_s"))
        ok = bool(ans) and ans.startswith("ERR") and same
        checks.append(ok)
        r.cap.note("CHECK step 1: answer '%s', prov show and dump (last_counter %s, timing) unchanged: %s"
                   % (ans, lc1, "ok" if ok else "FAIL"))
        r.cap.note("STEP 3 factory-reset CONFIRM")
        rec.send("RESET")
        if not rec.wait_for(lambda l: l.strip() == "READY", 3):
            raise Fail("setup: the recorder did not answer RESET")
        m = r.mark()
        r.cap.send("factory-reset CONFIRM")
        okline = r.wait(r"^OK factory-reset", m, 4)
        fault = r.wait(r"MSG msg_type=HUB_FAULT vest_id=\d+ code=NO_KEY t_ms=\d+", m, 25)
        time.sleep(16.0)                                   # >= 5 KEY_FAULT periods (2.3 s each) on the recorder
        t_ms = int(re.search(r"t_ms=(\d+)", fault).group(1)) if fault else None
        ok = okline is not None and fault is not None and t_ms <= 2000
        checks.append(ok)
        r.cap.note("CHECK step 3: %s; HUB_FAULT NO_KEY %s: %s"
                   % (okline or "no OK answer", ("%d ms after boot (limit 2000)" % t_ms) if fault else "MISSING", "ok" if ok else "FAIL"))
        show2 = pv.parse_show((r.cmd("prov show", r"^PROV role=hub", 4) or "").split(" | ")[-1])
        d2 = r.dump()
        lc2 = {n: d2["n"][n]["last_counter"] for n in d2["n"]}
        erased = bool(show2) and show2.get("key") == "not" and show2.get("vest") == "0" and show2.get("pass") == "not" \
            and show2.get("token") == "not" and "(default)" in show2.get("hb_s", "") and "(default)" in show2.get("margin_s", "")
        dh = [mo.RE_DHUBF.match(l.rstrip("\r")) for l in r.cap.lines[m:]]
        dh = [x for x in dh if x]
        acc_off = bool(dh) and dh[-1].group(1) == "0"
        ok = erased and not any(lc2.values()) and acc_off
        checks.append(ok)
        r.cap.note("CHECK step 3: prov show %s; dump last_counter %s (all 0), accept_enabled=%s (0): %s"
                   % ({k: show2.get(k) for k in keys} if show2 else None, lc2, dh[-1].group(1) if dh else "?", "ok" if ok else "FAIL"))
        rec.send("STAT")
        time.sleep(0.5)
        text = open(r.path, encoding="utf-8", errors="replace").read()
        noise = mo.noisy(text)
        me = mo.motor_edges(text)
        pat_ok, pat = mo.key_pattern(me)
        ok = pat_ok and not noise
        checks.append(ok)
        r.cap.note("CHECK step 3 KEY_FAULT pattern on the motor pin (recorder, %d edges): %s%s: %s"
                   % (len(me), pat, ("; " + mo.noise_msg(noise)) if noise else "", "ok" if ok else "FAIL"))
        rec.close()
        return r.finish(checks, "hub factory reset: refused without CONFIRM; CONFIRM -> NO_KEY, KEY_FAULT pattern, key/Wi-Fi/params/registry erased")
    except Fail as e:
        rec.close()
        return r.abort(e)


TC46S4_HUB = dict(HUB_FIELDS, hb="60", margin="30")
TC46S4_NODE = {"node": "1", "vest": "1", "settle": "0", "grace": "10", "hb": "60", "baseline": "1000", "key": pv.TEST_KEY_HEX}
TC46S4_RUN_S = 200                                       # >= 3 node heartbeats (60 s) after the events


class CapPortLog:
    """provision.Port log adapter: the node session goes into the hub capture as 'NODE >' / 'NODE <' lines (secrets masked)."""

    def __init__(self, cap):
        self.cap = cap

    def out(self, line):
        self.cap.note("NODE > " + line)

    def inp(self, line):
        self.cap.note("NODE < " + line)

    def note(self, line):
        self.cap.note("NODE # " + line)


def tc46_4(a):
    """TC-46 step 4: after the factory resets, re-provision hub and node with SC-01 (provision.py functions, public test key),
    run reset-counter on the hub for the node, then check normal operation: node packets accepted, accept_enabled=1, no
    HUB_FAULT and no KEY_FAULT pattern on the motor pin (edge recorder)."""
    import logger
    import s5_motor as mo
    r = HubRun("TC-46-4", a.hub, None, ["recorder=%s (ESP32-C3 tools/edge_recorder: GPIO 4 <- hub GPIO 5 motor pin, GND common)" % a.rec,
                                        "node=%s (ESP32-C3 node hook build, factory-reset in TC-46-node)" % a.node_port,
                                        "plan=provision hub (vest 1, hb 60, margin 30, test key last), provision node (node 1, "
                                        "vest 1, grace 10, hb 60, baseline 1000, test key last), hub reset-counter 1, then "
                                        "adc events and >= %d s of normal operation" % TC46S4_RUN_S])
    rec = logger.Capture(a.rec, 115200, r.path, None)
    checks = []
    node_port = None

    def hub_send(line, regex, timeout_s=4):
        m = r.mark()
        with r.cap._lock:
            r.cap._sent_at = len(r.cap.lines)
        r.cap.note("TX " + pv.mask(line))                   # the key line is logged as <hidden>
        r.cap.ser.write((line + "\n").encode())
        return r.wait(regex, m, timeout_s)
    try:
        time.sleep(0.5)
        rec.send("PING")
        if not rec.wait_for(lambda l: l.strip() == "PONG", 3):
            raise Fail("setup: the recorder does not answer PING")
        s0 = pv.parse_show((r.cmd("prov show", r"^PROV role=hub", 4) or "").split(" | ")[-1])
        if not s0 or s0.get("key") != "not":
            raise Fail("setup: the hub must be factory-reset (key not set) before step 4 (prov show: %s)" % s0)
        r.cap.note("STEP 4a provision the hub (SC-01 commands, key last; the hub restarts after the key)")
        m = r.mark()
        for line in pv.plan_commands("hub", TC46S4_HUB):
            ans = hub_send(line, r"^(OK|ERR)", 4)
            if not ans or not ans.split(" | ")[-1].startswith("OK"):
                raise Fail("setup: hub answered %s to %s" % (ans, pv.mask(line)))
        if not r.wait(r"^HUB running=1", m, 30):
            raise Fail("setup: the hub did not come back running after the key")
        time.sleep(1.0)
        s1 = pv.parse_show((r.cmd("prov show", r"^PROV role=hub", 4) or "").split(" | ")[-1])
        diffs = pv.check_show("hub", s1 or {}, TC46S4_HUB)
        ok = bool(s1) and not diffs and s1.get("running") == "1"
        checks.append(ok)
        r.cap.note("CHECK step 4 hub re-provisioned, prov show matches: %s%s" % ("ok" if ok else "FAIL", ("; " + "; ".join(diffs)) if diffs else ""))

        r.cap.note("STEP 4b provision the node (SC-01 functions on %s, key last; the node restarts 3 s after it)" % a.node_port)
        node_port = pv.Port(a.node_port, CapPortLog(r.cap))
        until = time.time() + 150
        while not port_present(a.node_port):
            if time.time() > until:
                raise Fail("setup: %s not present" % a.node_port)
            time.sleep(0.2)
        n0 = pv.show(node_port, 20, CapPortLog(r.cap))
        if not n0 or n0.get("key") != "not":
            raise Fail("setup: the node must be factory-reset before step 4 (prov show: %s)" % n0)
        for line in pv.plan_commands("node", TC46S4_NODE):
            ans = pv.command(node_port, line)
            if not ans or not ans.startswith("OK"):
                raise Fail("setup: node answered %s to %s" % (ans, pv.mask(line)))
        node_port.close()
        time.sleep(6.0)                                     # restart 3 s after the key, then USB re-enumerates
        n1 = pv.show(node_port, 30, CapPortLog(r.cap))
        awake = pv.command(node_port, "sleep off") if n1 else None
        diffs = pv.check_show("node", n1 or {}, TC46S4_NODE)
        ok = bool(n1) and not diffs and n1.get("run") == "active"
        checks.append(ok)
        r.cap.note("CHECK step 4 node re-provisioned, prov show matches (run=%s): %s%s"
                   % (n1.get("run") if n1 else None, "ok" if ok else "FAIL", ("; " + "; ".join(diffs)) if diffs else ""))
        if not awake or not awake.startswith("OK sleep off"):
            raise Fail("setup: the node did not confirm 'sleep off' (%s)" % awake)

        r.cap.note("STEP 4c reset-counter on the hub for node 1")
        rc_ans = r.cmd("reset-counter 1", r"^(OK|ERR)", 4)
        ok = bool(rc_ans) and rc_ans.split(" | ")[-1].startswith("OK")
        checks.append(ok)
        r.cap.note("CHECK step 4 hub 'reset-counter 1' answer: %s: %s" % (rc_ans, "ok" if ok else "FAIL"))

        r.cap.note("STEP 4d normal operation: rec RESET, node adc events, %d s" % TC46S4_RUN_S)
        rec.send("RESET")
        if not rec.wait_for(lambda l: l.strip() == "READY", 3):
            raise Fail("setup: the recorder did not answer RESET")
        m = r.mark()
        for v in ("2000", "50", "2000", "50"):
            ans = pv.command(node_port, "adc " + v)
            r.cap.note("NODE # adc %s -> %s" % (v, ans))
            time.sleep(15.0)
        pv.command(node_port, "sleep on")
        node_port.close()
        time.sleep(max(0.0, TC46S4_RUN_S - 60))
        acc = [e for e in r.acc_lines(m) if e["node"] == 1]
        d = r.dump()
        n1d = d["n"].get(1, {})
        dh = [mo.RE_DHUBF.match(l.rstrip("\r")) for l in r.cap.lines[m:]]
        dh = [x for x in dh if x]
        acc_on = bool(dh) and dh[-1].group(1) == "1"
        faults = [l for l in r.cap.lines[m:] if "HUB_FAULT" in l]
        ok = len(acc) >= 4 and acc_on and not faults and n1d.get("hmac_fail", 1) == 0 and n1d.get("replay", 1) == 0
        checks.append(ok)
        r.cap.note("CHECK step 4 events accepted: node 1 ACC %d (need >= 4, ctr %s..%s), accept_enabled=%s, hmac_fail=%s replay=%s, "
                   "HUB_FAULT lines %d: %s" % (len(acc), acc[0]["ctr"] if acc else "-", acc[-1]["ctr"] if acc else "-",
                                               dh[-1].group(1) if dh else "?", n1d.get("hmac_fail"), n1d.get("replay"), len(faults),
                                               "ok" if ok else "FAIL"))
        rec.send("STAT")
        time.sleep(0.5)
        text = open(r.path, encoding="utf-8", errors="replace").read()
        me = mo.motor_edges(text)
        pat_ok, pat = mo.key_pattern(me)
        ok = not pat_ok
        checks.append(ok)
        r.cap.note("CHECK step 4 no KEY_FAULT pattern on the motor pin (recorder, %d edges since RESET): %s: %s"
                   % (len(me), "KEY_FAULT pattern seen: " + pat if pat_ok else "not seen (" + pat + ")", "ok" if ok else "FAIL"))
        rec.close()
        return r.finish(checks, "re-provisioning hub and node restores normal operation: events accepted, no HUB_FAULT, no KEY_FAULT pattern")
    except Fail as e:
        if node_port:
            node_port.close()
        rec.close()
        return r.abort(e)


BOOT_LOST = "NODE BOOT NOT SEEN"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sprint", choices=("S6", "S7"), default="S6", help="S7: re-runs, logs in test_logs/S7")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("tc40", "tc41"):
        s = sub.add_parser(name)
        s.add_argument("--port", required=True)
    for name in ("tc41-4", "tc41-5", "tc73", "tc45-3"):
        s = sub.add_parser(name)
        s.add_argument("--hub", default="COM3")
        s.add_argument("--inj", default="COM8")
        s.add_argument("--node", type=int, default=2)
    s = sub.add_parser("tc43")
    s.add_argument("--hub", default="COM3")
    s.add_argument("--inj", default="COM8")
    s.add_argument("--node-port", default="COM4")
    s.add_argument("--node", type=int, default=1)
    s = sub.add_parser("tc44")
    s.add_argument("--node-port", default="COM4")
    s.add_argument("--obs", default="COM8")
    s.add_argument("--node", type=int, default=1)
    s.add_argument("--grace", type=int, default=10)
    s.add_argument("--hb", type=int, default=60)
    s = sub.add_parser("tc46-node")
    s.add_argument("--node-port", default="COM4")
    s.add_argument("--obs", default="COM8")
    s = sub.add_parser("tc46-hub")
    s.add_argument("--hub", default="COM3")
    s.add_argument("--rec", default="COM8")
    s = sub.add_parser("tc46-4")
    s.add_argument("--hub", default="COM3")
    s.add_argument("--rec", default="COM8")
    s.add_argument("--node-port", default="COM4")
    a = p.parse_args(argv)
    global SPRINT
    SPRINT = a.sprint                                       # log paths read it at call time
    try:
        return {"tc40": tc40, "tc41": tc41, "tc41-4": tc41_4, "tc41-5": tc41_5, "tc73": tc73, "tc43": tc43, "tc45-3": tc45_3, "tc44": tc44, "tc46-node": tc46_node, "tc46-hub": tc46_hub, "tc46-4": tc46_4}[a.cmd](a)
    except pv.ProvError as e:
        print("s6_bench.py: ERROR %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
