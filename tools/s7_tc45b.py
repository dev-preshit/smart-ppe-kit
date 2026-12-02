#!/usr/bin/env python3
"""TC-45b (TC-45 step 2, DECISIONS 2026-11-28 S6 report 4 Q1): the hub on Wi-Fi is a station only, and a port scan of its
IP finds no open port. TEST TOOL.

  py tools/s7_tc45b.py --hub COM3 --ip 192.168.29.40 --control-ip 192.168.29.1 [--rehearsal]

Steps (one log, test_logs/S7/TC-45b_<sha7>.log):
 1. firmware identity = HEAD (bench build, dump FW line), before anything else (RULES 4)
 2. the hub's station MAC from the PC's ARP table (after a ping), the PC's Wi-Fi scan (netsh wlan show networks
    mode=bssid): no BSSID within +-3 of the hub MAC (an ESP32 soft AP uses base MAC + 1), no SSID that looks like the hub
 3. control: nmap TCP top 20 of --control-ip (the router) must show >= 1 open port (the method sees open ports here);
    then nmap -Pn -sS -p- (TCP SYN through Npcap, all 65535 ports; the Windows connect scan -sT saw every hub port as
    "filtered" and took 205 s per 1000 ports, the SYN scan sees the hub's resets = closed, 1000 ports in ~13 s)
    and nmap -Pn -sU --top-ports 100 (UDP, needs Npcap). Both with --disable-arp-ping: nmap's own ARP probe got no
    answer from the power-saving hub in 0.8 s and called it down (try 1, f3ed652); the OS ARP cache is used instead
 4. the hub still answers (FW line again) after the scans
Pass: control sees an open port, no hub access point, 0 open TCP ports ("filtered" = no answer, not open), 0 UDP ports in state "open" ("open|filtered" is listed, not counted: UDP
gives no answer for a closed-or-filtered port on a host that drops ICMP), hub still running.
"""
import argparse
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import logger  # noqa: E402

NMAP_PATHS = (r"C:\Program Files (x86)\Nmap\nmap.exe", r"C:\Program Files\Nmap\nmap.exe", "nmap")


def nmap_exe():
    for p in NMAP_PATHS:
        if os.path.isabs(p) and os.path.exists(p):
            return p
    return "nmap"


def mac_int(mac):
    return int(re.sub(r"[^0-9a-fA-F]", "", mac), 16)


def arp_mac(arp_text, ip):
    """The MAC of ip in 'arp -a' output (Windows: 192.168.29.40  1c-db-d4-43-f6-cc  dynamic)."""
    m = re.search(r"^\s*%s\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})\b" % re.escape(ip), arp_text, re.M)
    return m.group(1).replace("-", ":").lower() if m else None


def bssids(netsh_text):
    """[(ssid, bssid)] from 'netsh wlan show networks mode=bssid'."""
    out, ssid = [], None
    for ln in netsh_text.splitlines():
        m = re.match(r"^SSID \d+ : ?(.*)$", ln.strip())
        if m:
            ssid = m.group(1).strip()
            continue
        m = re.match(r"^BSSID \d+\s*: ([0-9a-fA-F:]{17})", ln.strip())
        if m:
            out.append((ssid, m.group(1).lower()))
    return out


def ap_problems(hub_mac, nets):
    bad = []
    h = mac_int(hub_mac)
    for ssid, b in nets:
        if abs(mac_int(b) - h) <= 3:
            bad.append("BSSID %s (SSID '%s') is next to the hub MAC %s" % (b, ssid, hub_mac))
        elif re.search(r"(?i)esp|ppe|hub", ssid or ""):
            bad.append("SSID '%s' (BSSID %s) looks like a hub access point" % (ssid, b))
    return bad


def open_ports(nmap_text):
    """[(port/proto, state, service)] for lines whose state is exactly 'open'; and the open|filtered ones apart."""
    hard, soft = [], []
    for ln in nmap_text.splitlines():
        m = re.match(r"^(\d+/(?:tcp|udp))\s+(\S+)\s*(\S*)", ln.strip())
        if not m:
            continue
        if m.group(2) == "open":
            hard.append(m.groups())
        elif m.group(2) == "open|filtered":
            soft.append(m.groups())
    return hard, soft


def scanned_all(nmap_text, n):
    """nmap printed a result for the host: 'Not shown: N closed ...' or every port listed; True if the host was scanned."""
    return bool(re.search(r"Nmap done: 1 IP address \(1 host up\)", nmap_text))


class Log:
    def __init__(self, path, header):
        self.f = open(path, "x", encoding="utf-8", newline="\n")
        for h in header:
            self.f.write("# %s\n" % h)

    def note(self, text):
        for ln in text.splitlines() or [""]:
            self.f.write("%s | %s\n" % (logger.now_iso(), ln))
        self.f.flush()
        print(text)

    def close(self):
        self.f.close()


def run(cmd, timeout):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
    except subprocess.TimeoutExpired:
        return -1, "TIMEOUT after %d s (the log keeps a VERDICT: the check fails)" % timeout
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main(argv=None):
    import s5_bench
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", required=True)
    ap.add_argument("--ip", required=True)
    ap.add_argument("--control-ip", required=True, help="a host on the same LAN with an open TCP port (the router)")
    ap.add_argument("--rehearsal", action="store_true")
    a = ap.parse_args(argv)
    if not all(re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", x) for x in (a.ip, a.control_ip)):
        sys.exit("ERROR: --ip must be an IPv4 address")
    if not a.rehearsal and subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=os.path.dirname(HERE)).returncode != 0:
        sys.exit("ERROR: tracked files are modified: commit before an evidence run")
    sha = logger.git_sha7()
    fw = s5_bench.fw_check(a.hub)                                  # exits before any log on a mismatch
    path = logger.log_path("TC-45b", sprint="scratch" if a.rehearsal else "S7")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    header = [h for h in logger.header_lines("TC-45b", False) if not h.startswith("tool=")]
    header += ["tool=s7_tc45b.py (netsh, arp, nmap)", "mode=%s" % ("rehearsal (not evidence)" if a.rehearsal else "evidence"),
               fw, "hub_ip=%s" % a.ip,
               "plan: hub station MAC from ARP; Wi-Fi scan shows no hub AP; nmap TCP all ports + UDP top 100; hub alive after"]
    log = Log(path, header)
    print("log:", path)
    checks = []
    try:
        rc, out = run(["ping", "-n", "3", a.ip], 30)
        log.note("STEP ping %s (rc %d)\n%s" % (a.ip, rc, out.strip()))
        rc, out = run(["arp", "-a", a.ip], 15)
        mac = arp_mac(out, a.ip)
        log.note("STEP arp -a %s -> station MAC %s" % (a.ip, mac))
        if not mac:
            log.note("VERDICT FAIL the hub IP is not in the ARP table (wrong --ip, or the hub is not on Wi-Fi)")
            return 1
        rc, out = run(["netsh", "wlan", "show", "networks", "mode=bssid"], 30)
        nets = bssids(out)
        log.note("STEP Wi-Fi scan (netsh wlan show networks mode=bssid): %d BSSIDs\n%s" % (len(nets), "\n".join("  %s  %s" % (b, s) for s, b in nets)))
        bad = ap_problems(mac, nets)
        ok = len(nets) > 0 and not bad
        checks.append(ok)
        log.note("CHECK no hub access point (no BSSID within +-3 of %s, no hub-like SSID): %s%s" % (mac, "ok" if ok else "FAIL",
                                                                                                    "" if nets else " (the scan saw no network at all)") +
                 ("".join("\n  " + b for b in bad)))
        nm = nmap_exe()
        rc, ver = run([nm, "--version"], 30)
        log.note("STEP %s" % ver.strip().splitlines()[0] if ver.strip() else "STEP nmap version unknown")
        rc, out = run([nm, "-Pn", "-sS", "--top-ports", "20", "-T4", "--reason", a.control_ip], 600)
        log.note("STEP control nmap -Pn -sS --top-ports 20 %s (rc %d)\n%s" % (a.control_ip, rc, out.strip()))
        hard, _ = open_ports(out)
        ok = rc == 0 and len(hard) >= 1
        checks.append(ok)
        log.note("CHECK control: %d open ports on %s %s (the scan method sees an open port): %s"
                 % (len(hard), a.control_ip, [h[0] for h in hard], "ok" if ok else "FAIL"))
        t0 = time.time()
        targs = ["-Pn", "--disable-arp-ping", "-sS", "-p-", "-T4", "--reason", a.ip]
        rc, out = run([nm] + targs, 5400)
        log.note("STEP nmap %s (rc %d, %.0f s)\n%s" % (" ".join(targs), rc, time.time() - t0, out.strip()))
        hard, _ = open_ports(out)
        ok = rc == 0 and scanned_all(out, 65535) and not hard
        checks.append(ok)
        states = "; ".join(re.findall(r"(?m)^(?:All 65535 scanned ports.*|Not shown: .*)$", out)) or "states listed above"
        log.note("CHECK TCP: %d open of 65535 %s (%s): %s" % (len(hard), [h[0] for h in hard], states, "ok" if ok else "FAIL"))
        t0 = time.time()
        rc, out = run([nm, "-Pn", "--disable-arp-ping", "-sU", "--top-ports", "100", "-T4", "--reason", a.ip], 3600)
        log.note("STEP nmap -Pn --disable-arp-ping -sU --top-ports 100 -T4 --reason %s (rc %d, %.0f s)\n%s" % (a.ip, rc, time.time() - t0, out.strip()))
        hard, soft = open_ports(out)
        ok = rc == 0 and scanned_all(out, 100) and not hard
        checks.append(ok)
        log.note("CHECK UDP: %d open %s, %d open|filtered %s (not counted): %s" % (len(hard), [h[0] for h in hard], len(soft),
                                                                                  [s[0] for s in soft], "ok" if ok else "FAIL"))
        try:
            fw2 = s5_bench.fw_check(a.hub)
            ok = fw2 == fw
        except SystemExit as e:
            fw2, ok = "fw_check failed: %s" % e, False
        checks.append(ok)
        log.note("CHECK hub still running after the scans (%s): %s" % (fw2, "ok" if ok else "FAIL"))
        if logger.git_sha7() != sha:
            log.note("VERDICT BLOCKED HEAD changed during the run")
            return 3
        if all(checks):
            log.note("VERDICT PASS hub is a Wi-Fi station only: no access point, 0 open TCP of 65535, 0 open UDP of top 100")
            return 0
        log.note("VERDICT FAIL checks %s" % checks)
        return 1
    finally:
        log.close()
        if a.rehearsal:
            print("(rehearsal: not evidence, no row)")


if __name__ == "__main__":
    sys.exit(main())
