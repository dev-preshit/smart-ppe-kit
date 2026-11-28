#!/usr/bin/env python3
"""s6_bench.py - S6 bench driver for the provisioning tests (TEST TOOL, not shipped).

  py tools/s6_bench.py tc40 --port COM4      # TC-40 node provisioning: write all, power-cycle + show, out-of-range one by one
  py tools/s6_bench.py tc41 --port COM3      # TC-41 steps 1-3 hub provisioning: the same for the hub

One log per run: test_logs/S6/<TC>_<sha7>.log (refuses an existing file, RULES 5). The tree must be clean (the log names
HEAD). Only the public test key (Appendix A) is used; key, Wi-Fi password and token never appear in the log (provision.mask).
The power cycle is a real one: the owner unplugs the board's USB cable, the driver sees the port disappear and come back.
"""
import argparse
import datetime
import os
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


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("tc40", "tc41"):
        s = sub.add_parser(name)
        s.add_argument("--port", required=True)
    a = p.parse_args(argv)
    try:
        return {"tc40": tc40, "tc41": tc41}[a.cmd](a)
    except pv.ProvError as e:
        print("s6_bench.py: ERROR %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
