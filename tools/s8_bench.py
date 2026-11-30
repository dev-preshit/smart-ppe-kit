#!/usr/bin/env python3
"""S8 dashboard bench driver (TC-60, TC-61, TC-62, TC-63). TEST TOOL. PC only: no board, no serial port.

One process runs the gateway stub (tools/gateway_stub.py, thread, 127.0.0.1, random per-run token that is never
written anywhere), the dashboard (dashboard/dashboard.py, thread, following the stub's JSONL) and a headless
Microsoft Edge on http://127.0.0.1:<dash>/?report=1. The driver posts synthetic hub messages (valid against
tools/schema/uplink.schema.json) to the stub like the hub does (token header, hub_seq from 0 at HUB_BOOT, age_ms at send
time). The page posts what its DOM shows after every render (POST /api/seen); "displayed" = that DOM text, and
"display time" = the PC time the dashboard received that report. Arrival = the stub's arrival stamp (same PC clock).
Expected values are computed by this driver from what it injected (the oracle), never read from the dashboard.

  py tools/s8_bench.py tc60|tc61|tc62|tc63 [--rehearsal]
  py tools/s8_bench.py result --tc TC-60 --result PASS [--sha abc1234]      # one summary_s8.csv row from the log
Logs: test_logs/S8/<TC>_<sha7>.log (driver notes, displayed values, VERDICT) + <TC>_<sha7>.gw.jsonl (stub).
--rehearsal writes under test_logs/scratch ("not evidence").
"""
import argparse
import datetime
import http.client
import json
import os
import random
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "dashboard"))
import gateway_stub as gws  # noqa: E402
import logger  # noqa: E402
import dashboard as dash  # noqa: E402

SPRINT = "S8"
EDGE_DIRS = (r"C:\Program Files (x86)\Microsoft\Edge\Application", r"C:\Program Files\Microsoft\Edge\Application")
LIMIT_S = 5.0            # FR-60, FR-63
WAIT_S = 10.0            # keep waiting past the limit so a late display is measured, not just "missing"
VEST = 1
ROLES = {1: "LEFT_BOOT", 2: "RIGHT_BOOT", 3: "LEFT_GLOVE", 4: "RIGHT_GLOVE", 5: "HELMET"}
FLAG_HB, FLAG_EV, LOW = 0x40, 0x60, 0x08
RE_VERDICT = re.compile(r"VERDICT (PASS|FAIL)\b")


class Fail(Exception):
    pass


def show_time(t):
    """Expected page text for a PC time (local, ms)."""
    if t is None:
        return "-"
    ms = int(round(t * 1000))
    return datetime.datetime.fromtimestamp(ms // 1000).strftime("%Y-%m-%d %H:%M:%S.") + "%03d" % (ms % 1000)


def parse_shown(s):
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f").timestamp()


def find_edge():
    for d in EDGE_DIRS:
        exe = os.path.join(d, "msedge.exe")
        if os.path.exists(exe):
            vers = sorted((v for v in os.listdir(d) if re.match(r"^\d+\.\d+\.\d+\.\d+$", v)),
                          key=lambda v: [int(x) for x in v.split(".")])
            return exe, vers[-1] if vers else "unknown"
    return None, None


def tree_dirty():
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=logger.REPO, capture_output=True, text=True)
    return bool(r.stdout.strip())


class Bench:
    def __init__(self, tc, rehearsal=False, gw_port=18080, dash_port=18090, root=None):
        self.tc, self.sha = tc, logger.git_sha7()
        base = os.path.join(root or logger.REPO, "test_logs")
        self.path = logger.log_path(tc, sprint="scratch" if rehearsal else SPRINT, sha=self.sha, root=base)
        self.gw = self.path[:-4] + ".gw.jsonl"
        for p in (self.path, self.gw):
            if os.path.exists(p):
                raise Fail("%s exists; the driver never appends to an earlier run's log" % p)
        if not rehearsal and tree_dirty():
            raise Fail("tracked files differ from HEAD: commit the tool change before an evidence run (RULES 3)")
        validator = gws.load_validator()
        if validator is None:
            raise Fail("jsonschema is not installed: the stub cannot check the messages")
        exe, ver = find_edge()
        if not exe:
            raise Fail("Microsoft Edge not found")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "w", encoding="utf-8", newline="\n")
        for h in ["tc=%s" % tc, "sha=%s" % self.sha, "date=%s" % logger.now_iso(), "tool=tools/s8_bench.py %s" % tc.lower(),
                  "mode=%s" % ("rehearsal (not evidence)" if rehearsal else "evidence"),
                  "equipment: PC only (no board); gateway stub SC-05 + dashboard/dashboard.py in the driver process on 127.0.0.1; "
                  "browser Microsoft Edge %s headless (EQ browser); messages checked by tools/schema/uplink.schema.json" % ver,
                  "display = the page's own DOM text reported after each render (POST /api/seen); times = PC wall clock",
                  "count: full test-plan count"]:
            self.f.write("# %s\n" % h)
        self.f.flush()
        self.lock = threading.Lock()
        self.token = secrets.token_hex(16)
        self.gst = gws.State(token=self.token, validator=validator)
        self.gsrv = gws.make_server("127.0.0.1", gw_port, self.gw, self.gst)
        self.dsrv, self.model, self.fol = dash.make_server(self.gw, "127.0.0.1", dash_port)
        self.gw_port, self.dash_port = gw_port, dash_port
        for target in (self.gsrv.serve_forever, self.dsrv.serve_forever):
            threading.Thread(target=target, daemon=True).start()
        self.fol.start()
        self.gw_pos = 0
        self.recs = []
        self.seq = -1
        self.fails = []
        self.edge = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                                      "--user-data-dir=" + tempfile.mkdtemp(prefix="s8_edge_"),
                                      "http://127.0.0.1:%d/?report=1" % dash_port],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not self.wait_seen(lambda r: True, 30)[0]:
            self.close()
            raise Fail("the page never reported (browser did not load the dashboard in 30 s)")
        self.note("page up: first report received")

    # --- log ---------------------------------------------------------------------------------------------------
    def note(self, text):
        with self.lock:
            self.f.write("%s | %s\n" % (logger.now_iso(), text))
            self.f.flush()

    def check(self, ok, text):
        self.note(("OK   " if ok else "FAIL ") + text)
        if not ok:
            self.fails.append(text)
        return ok

    # --- gateway side ------------------------------------------------------------------------------------------
    def _read_gw(self):
        with open(self.gw, "rb") as f:
            f.seek(self.gw_pos)
            data = f.read()
        cut = data.rfind(b"\n") + 1
        self.gw_pos += cut
        for line in data[:cut].splitlines():
            if line.strip():
                self.recs.append(json.loads(line))

    def send(self, msg_type, age_ms=0, seq=None, expect=200, **fields):
        """POST one hub message like the hub does. Returns (arrival wall time, event time) of the record the stub
        stored. A POST that fails at the transport (connect or answer timeout, reset) is retried with the same hub_seq
        and age_ms grown by the time since the first try (spec 10.2); the stub de-duplicates on (epoch, hub_seq), so
        the message is stored once. Why: on this PC some loopback connections stall for seconds (seen with the stub
        alone, 2026-11-30). An HTTP status is never retried here (TC-61 handles 503 itself)."""
        if msg_type == "HUB_BOOT":
            self.seq = 0
        elif seq is None:
            self.seq += 1
        hs = self.seq if seq is None else seq
        t_first = time.monotonic()
        status, err = None, None
        for i in range(8):
            m = {"msg_type": msg_type, "vest_id": VEST, "hub_seq": hs,
                 "age_ms": age_ms + int((time.monotonic() - t_first) * 1000)}
            m.update(fields)
            try:
                c = http.client.HTTPConnection("127.0.0.1", self.gw_port, timeout=5)
                c.sock = socket.create_connection(("127.0.0.1", self.gw_port), timeout=2.0)
                c.sock.settimeout(5)
                c.request("POST", "/uplink", body=json.dumps(m),
                          headers={"Content-Type": "application/json", gws.TOKEN_HEADER: self.token})
                status = c.getresponse().status
                c.close()
                took = time.monotonic() - t_first
                if took > 1.0:
                    self.note("post %s hub_seq %d took %.3f s (PC loopback)" % (msg_type, hs, took))
                break
            except OSError as e:
                err = e
                self.note("post %s hub_seq %d try %d: %r, retry (PC loopback)" % (msg_type, hs, i + 1, e))
                time.sleep(0.2)
        else:
            raise Fail("post %s hub_seq %d: no answer in 8 tries (%r)" % (msg_type, hs, err))
        self._read_gw()
        mine = [r for r in self.recs if isinstance(r.get("msg"), dict) and r["msg"].get("hub_seq") == hs
                and r.get("epoch") == self.gst.epoch]
        stored = [r for r in mine if r.get("stored")]
        if status != expect or (expect == 200 and not stored):
            raise Fail("post %s hub_seq %s: HTTP %s (want %s), stub record %s" % (msg_type, hs, status, expect,
                                                                               "stored" if stored else "not stored"))
        if expect != 200:
            return None, None
        r = stored[-1]
        if r.get("schema") != "ok":
            raise Fail("stub stored a schema-invalid message: %s" % json.dumps(r)[:300])
        arr = datetime.datetime.fromisoformat(r["arrival"]).timestamp()
        return arr, arr - r["msg"]["age_ms"] / 1000.0

    def ctl(self, **kw):
        self.note("stub control %s -> %s" % (kw, self.gst.ctl(kw)))

    # --- page side ---------------------------------------------------------------------------------------------
    def seen(self):
        with dash.Handler.seen_lock:
            return dash.Handler.seen

    def wait_seen(self, pred, timeout=WAIT_S, after=None):
        """(display time, report) of the first page report that satisfies pred, else (None, newest report).
        after: only a report the page made after this PC time counts (a report from before the message arrived
        proves nothing about that message)."""
        t_end = time.time() + timeout
        last = None
        while time.time() < t_end:
            s = self.seen()
            if s and (after is None or s["t"] >= after):
                last = s
                if pred(s["report"]):
                    return s["t"], s["report"]
            time.sleep(0.02)
        return None, (last or {}).get("report")

    def close(self):
        verdict = "PASS" if not self.fails else "FAIL"
        self.note("VERDICT %s (%d failed checks)" % (verdict, len(self.fails)))
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.edge.pid)], capture_output=True)
        except OSError:
            self.edge.kill()
        self.fol.stop = True
        self.gsrv.shutdown()
        self.dsrv.shutdown()
        self.f.close()
        return verdict


# --- oracle helpers ---------------------------------------------------------------------------------------------
def node_row(n, st):
    """Expected node table row (7 cells) for the driver's view of node n."""
    b, f = st.get("battery"), st.get("flags")
    state = st.get("state", "UNKNOWN")
    return [str(n), ROLES[n], state,
            "-" if b is None else ("n/a" if b == 255 else "%d %%" % b),
            "-" if f is None else ("LOW" if f & LOW else "ok"),
            show_time(st.get("last_seen")),
            {"OFFLINE": "offline", "WORN": "online", "NOT_WORN": "online"}.get(state, "unknown")]


class Vest:
    """The driver's model of what it injected, plus hub-like message generation."""

    def __init__(self, b):
        self.b = b
        self.nodes = {n: {} for n in ROLES}
        self.compliance = "UNKNOWN"

    def boot(self):
        r = self.b.send("HUB_BOOT", detail={"reset_reason": "POWERON", "fw": "s8-bench"})
        for st in self.nodes.values():
            st["state"] = "UNKNOWN"
        self.compliance = "NON_COMPLIANT"
        return r

    def packet(self, n, state, battery, pkt="EVENT", age_ms=0):
        flags = (FLAG_EV if pkt == "EVENT" else FLAG_HB) | (LOW if battery <= 20 else 0)
        arr, ev = self.b.send("PACKET", age_ms=age_ms, node_id=n, state=state, pkt_type=pkt, battery=battery, flags=flags,
                              counter=random.randint(1, 10 ** 6))
        self.nodes[n].update(state=state, battery=battery, flags=flags, last_seen=ev)
        return arr, ev

    def offline(self, n, last_seen_age_s):
        arr, ev = self.b.send("NODE_OFFLINE", node_id=n, state="OFFLINE", detail={"last_seen_age_s": last_seen_age_s})
        self.nodes[n].update(state="OFFLINE", last_seen=ev - last_seen_age_s)
        return arr, ev

    def status(self, entries, age_ms=0):
        """entries: {n: (state, battery, last_seen_age_s)} for all 5 nodes."""
        nodes = []
        for n in sorted(entries):
            state, batt, ls = entries[n]
            nodes.append({"node_id": n, "state": state, "battery": batt, "flags": FLAG_HB | (LOW if batt <= 20 else 0),
                          "last_seen_age_s": ls})
        diag = {"rx_total": 0, "drop_len": 0, "drop_ver": 0, "drop_vest": 0, "drop_node": 0, "drop_state": 0,
                "scan_quiet_60s": 0, "nodes": [{"node_id": n, "hmac_fail": 0, "dup_count": 0, "replay_count": 0,
                                                "gap_count": 0, "accepted": 0} for n in ROLES]}
        arr, ev = self.b.send("HUB_STATUS", age_ms=age_ms, detail={"uptime_s": 100, "nodes": nodes, "diag": diag,
                                                                   "buffer_fill": 0, "dropped": 0, "superseded": 0})
        for e in nodes:
            self.nodes[e["node_id"]].update(state=e["state"], battery=e["battery"], flags=e["flags"],
                                             last_seen=ev - e["last_seen_age_s"])
        self.compliance = "COMPLIANT" if all(e["state"] == "WORN" for e in nodes) else "NON_COMPLIANT"
        return arr, ev

    def compliance_update(self):
        """Like the hub: one COMPLIANCE message when the vest state changes. Returns (arrival, ev) or None."""
        want = "COMPLIANT" if all(st.get("state") == "WORN" for st in self.nodes.values()) else "NON_COMPLIANT"
        if want == self.compliance:
            return None
        bad = [n for n, st in sorted(self.nodes.items()) if st.get("state") != "WORN"]
        r = self.b.send("COMPLIANCE", state=want, detail={"nodes_not_ok": bad})
        self.compliance = want
        return r

    def table(self):
        return [node_row(n, self.nodes[n]) for n in sorted(self.nodes)]


def expect_view(b, v, arrival, what, also=None):
    """Wait until the page shows exactly the driver's node table and vest compliance; check the latency."""
    want_nodes, want_c = v.table(), v.compliance

    def pred(r):
        return r.get("nodes") == want_nodes and r.get("compliance") == want_c and r.get("vest") == "#%d" % VEST and \
            (also is None or also(r))
    t, rep = b.wait_seen(pred, after=arrival)
    if t is None:
        b.check(False, "%s: page never showed the expected view in %.0f s; shown nodes=%s compliance=%s; want nodes=%s "
                       "compliance=%s" % (what, WAIT_S, (rep or {}).get("nodes"), (rep or {}).get("compliance"), want_nodes, want_c))
        return None
    lat = t - arrival
    b.check(lat <= LIMIT_S, "%s: shown %.3f s after arrival (limit %.0f s)" % (what, lat, LIMIT_S))
    return lat


# --- TC-60 live status --------------------------------------------------------------------------------------------
def tc60(b):
    v = Vest(b)
    lats = []

    def step(what, r, also=None):
        lat = expect_view(b, v, r[0], what, also)
        if lat is not None:
            lats.append(lat)
    b.note("STEP 0 hub boot: every node UNKNOWN, vest NON_COMPLIANT")
    step("HUB_BOOT", v.boot())
    b.note("STEP 1 one EVENT per node: states, battery (incl. low and n/a), low-battery flag, last seen (some with age_ms)")
    plan = [(1, "WORN", 95, 0), (2, "NOT_WORN", 15, 2500), (3, "WORN", 60, 0), (4, "WORN", 20, 1200), (5, "NOT_WORN", 255, 0)]
    for n, state, batt, age in plan:
        step("EVENT node %d %s batt %d age_ms %d" % (n, state, batt, age), v.packet(n, state, batt, age_ms=age))
    b.note("STEP 2 HEARTBEAT per node with new values; vest becomes COMPLIANT")
    for n, state, batt in [(1, "WORN", 94), (2, "WORN", 21), (3, "WORN", 8), (4, "WORN", 77), (5, "WORN", 100)]:
        r = v.packet(n, state, batt, pkt="HEARTBEAT")
        step("HEARTBEAT node %d %s batt %d" % (n, state, batt), r)
        c = v.compliance_update()
        if c:
            step("COMPLIANCE %s" % v.compliance, c)
    b.note("STEP 3 HUB_STATUS: states, battery, last seen from last_seen_age_s (buffered, age_ms 3000; sent 4 s after "
           "the last packet so its event time is the newest)")
    time.sleep(4.0)
    step("HUB_STATUS", v.status({1: ("WORN", 93, 12), 2: ("WORN", 19, 40), 3: ("NOT_WORN", 7, 3), 4: ("WORN", 76, 300),
                                 5: ("WORN", 99, 61)}, age_ms=3000))
    b.note("STEP 4 offline: NODE_OFFLINE for nodes 2 and 5, then node 2 comes back")
    for n, ls in ((2, 780), (5, 781)):
        step("NODE_OFFLINE node %d last_seen_age_s %d" % (n, ls), v.offline(n, ls))
    step("EVENT node 2 back WORN", v.packet(2, "WORN", 18))
    b.note("STEP 5 vest compliance back: node 3 and 5 WORN")
    for n, batt in ((3, 9), (5, 98)):
        step("EVENT node %d WORN" % n, v.packet(n, "WORN", batt))
        c = v.compliance_update()
        if c:
            step("COMPLIANCE %s" % v.compliance, c)
    b.note("RESULT every field: %s; checks %d; latency arrival->display max %.3f s, mean %.3f s (limit %.0f s)" % (
        "match" if not b.fails else "MISMATCH", len(lats), max(lats or [0]), sum(lats) / max(1, len(lats)), LIMIT_S))
    rep = b.seen()["report"]
    b.note("final node table shown: %s" % json.dumps(rep["nodes"]))


# --- TC-61 arrival time and age_ms ---------------------------------------------------------------------------------
def tc61(b):
    v = Vest(b)
    v.boot()
    b.note("STEP 1 uplink down (stub fail mode), event happens, hub buffers it; uplink restored exactly 120 s later")
    b.ctl(mode="fail")
    t_ev_wall, t_ev_mono = time.time(), time.monotonic()
    b.note("real event time %s (PC clock): node 1 NOT_WORN EVENT generated" % show_time(t_ev_wall))
    restore = t_ev_mono + 120.0

    def restorer():
        time.sleep(max(0.0, restore - time.monotonic()))
        b.ctl(mode="ok")
        b.note("uplink restored %.3f s after the event" % (time.monotonic() - t_ev_mono))
    threading.Thread(target=restorer, daemon=True).start()
    delay, tries = 1.0, 0
    seq = b.seq + 1
    while True:                                  # hub retry: 1 s, doubling, capped at 30 s (spec 10.2)
        age = int((time.monotonic() - t_ev_mono) * 1000)
        tries += 1
        try:
            arr, ev = b.send("PACKET", age_ms=age, seq=seq, expect=200, node_id=1, state="NOT_WORN", pkt_type="EVENT",
                             battery=80, flags=FLAG_EV, counter=1234)
            break
        except Fail as e:
            if "HTTP 503" not in str(e):
                raise
            b.note("try %d age_ms %d: 503 (uplink down), retry in %.0f s" % (tries, age, delay))
        time.sleep(delay)
        delay = min(delay * 2, 30.0)
    b.seq = seq
    v.nodes[1].update(state="NOT_WORN", battery=80, flags=FLAG_EV, last_seen=ev)
    b.note("delivered on try %d: age_ms %d, arrival %s, arrival - age_ms = %s" % (tries, age, show_time(arr), show_time(ev)))
    b.check(arr - t_ev_wall >= 119.0, "message really arrived late: arrival - real event = %.3f s (>= 119 s)" % (arr - t_ev_wall))
    b.note("STEP 2 read the event time on the dashboard (history row hub_seq %d and node 1 last seen)" % seq)

    def has(r):
        return any(h[4] == str(seq) for h in r.get("history", []))
    t, rep = b.wait_seen(has, after=arr)
    if not b.check(t is not None, "history row for hub_seq %d shown" % seq):
        return
    row = [h for h in rep["history"] if h[4] == str(seq)][0]
    b.note("history row shown: %s" % json.dumps(row))
    shown = parse_shown(row[0])
    b.check(abs(shown - t_ev_wall) <= 1.0, "event time shown %s vs real event %s: diff %+.3f s (limit +/- 1 s)" % (
        row[0], show_time(t_ev_wall), shown - t_ev_wall))
    b.check(row[5] == show_time(arr), "arrival column %s = stub arrival %s" % (row[5], show_time(arr)))
    n1 = rep["nodes"][0]
    shown_ls = parse_shown(n1[5]) if n1[5] != "-" else None
    b.check(shown_ls is not None and abs(shown_ls - t_ev_wall) <= 1.0,
            "node 1 last seen shown %s vs real event: diff %s" % (n1[5], "n/a" if shown_ls is None else "%+.3f s" % (shown_ls - t_ev_wall)))
    b.note("display %.3f s after arrival" % (t - arr))


# --- TC-62 history ------------------------------------------------------------------------------------------------
def tc62(b, count=1000, seed=62):
    rng = random.Random(seed)
    v = Vest(b)
    barr, bev = v.boot()
    b.note("STEP 1 inject %d events (EVENT packets + the COMPLIANCE messages they cause, incl. compliance-restored), "
           "seed %d, 20 ms apart" % (count, seed))
    injected = [(b.seq, None)]                   # (hub_seq, expected row) ; HUB_BOOT first
    n_events = n_restored = 0

    def add(r, node, typ, state):
        injected.append((b.seq, [show_time(r[1]), "" if node is None else str(node), typ, state, str(b.seq), show_time(r[0])]))
    injected[0] = (0, [show_time(bev), "", "HUB_BOOT", "", "0", show_time(barr)])
    state = {n: None for n in ROLES}
    while n_events < count:
        if any(s is None for s in state.values()):
            n = [k for k, s in state.items() if s is None][0]
            new = "WORN"
        else:
            n = rng.choice(list(ROLES))
            new = "NOT_WORN" if state[n] == "WORN" else "WORN"
            if rng.random() < 0.5 and new == "NOT_WORN" and sum(s == "NOT_WORN" for s in state.values()) >= 2:
                continue
        state[n] = new
        r = v.packet(n, new, rng.randint(21, 100))
        add(r, n, "EVENT", new)
        n_events += 1
        if n_events < count:
            c = v.compliance_update()
            if c:
                typ = "COMPLIANCE_RESTORED" if v.compliance == "COMPLIANT" else "COMPLIANCE"
                n_restored += typ == "COMPLIANCE_RESTORED"
                add(c, None, typ, v.compliance)
                n_events += 1
        time.sleep(0.02)
    b.note("injected %d events (%d compliance-restored) + HUB_BOOT, hub_seq 0..%d" % (n_events, n_restored, b.seq))
    b.check(n_events == count, "event count %d = %d" % (n_events, count))
    b.check(n_restored >= 1, "at least one compliance-restored event injected (%d)" % n_restored)
    want = [row for _, row in sorted(injected, key=lambda x: x[0], reverse=True)]   # newest first; event times increase with seq
    b.note("STEP 2 check order (newest first), timestamps and the compliance-restored entries on the page")
    last_arr = datetime.datetime.fromisoformat(b.recs[-1]["arrival"]).timestamp()
    t, rep = b.wait_seen(lambda r: len(r.get("history", [])) >= len(want), after=last_arr)
    if not b.check(t is not None, "page shows %d history rows (HUB_BOOT + %d events)" % (len(want), count)):
        return
    b.note("all rows shown %.3f s after the last arrival" % (t - last_arr))
    shown = rep["history"]
    b.check(len(shown) == len(want), "history length shown %d = %d" % (len(shown), len(want)))
    bad = [i for i, (s, w) in enumerate(zip(shown, want)) if s != w]
    b.check(not bad, "every row equals the injected event (time, node, type, state, hub_seq, arrival): %d mismatches%s" % (
        len(bad), "" if not bad else "; first at row %d shown %s want %s" % (bad[0], shown[bad[0]], want[bad[0]])))
    times = [parse_shown(s[0]) for s in shown]
    b.check(all(times[i] >= times[i + 1] for i in range(len(times) - 1)), "event times non-increasing down the list (newest first)")
    seqs = [int(s[4]) for s in shown]
    b.check(seqs == sorted(seqs, reverse=True), "hub_seq strictly newest first (%d .. %d)" % (seqs[0], seqs[-1]))
    rest = [s for s in shown if s[2] == "COMPLIANCE_RESTORED"]
    b.check(len(rest) == n_restored and all(re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}$", s[0]) for s in rest),
            "compliance-restored entries shown with timestamps: %d (first %s)" % (len(rest), rest[0] if rest else None))
    b.note("history shown (newest first, %d rows):" % len(shown))
    for s in shown:
        b.note("ROW " + " | ".join(s))


# --- TC-63 alerts -------------------------------------------------------------------------------------------------
def tc63(b):
    v = Vest(b)
    v.boot()
    all_worn = {n: ("WORN", 80, 5) for n in ROLES}
    arr, _ = v.status(all_worn)
    for n in ROLES:
        arr, _ = v.packet(n, "WORN", 80)
    r = v.compliance_update()
    arr = r[0] if r else arr                     # latency from the LAST message of the baseline

    def alerts_are(keys):
        return lambda rep: sorted(rep.get("alerts", [])) == sorted(keys)

    def timed(what, r, keys):
        t, rep = b.wait_seen(alerts_are(keys), after=r[0])
        if t is None:
            b.check(False, "%s: alerts shown %s, want %s (waited %.0f s)" % (what, (rep or {}).get("alerts"), keys, WAIT_S))
            return
        b.check(t - r[0] <= LIMIT_S, "%s: alerts %s shown %.3f s after arrival (limit %.0f s)" % (what, keys or "none", t - r[0], LIMIT_S))
    timed("baseline all WORN + HUB_STATUS", (arr,), [])
    b.note("STEP 1a NOT_WORN on node 3, then resolved")
    timed("raise NOT_WORN node 3", v.packet(3, "NOT_WORN", 80), ["NOT_WORN:3"])
    v.compliance_update()
    timed("clear NOT_WORN node 3", v.packet(3, "WORN", 80), [])
    v.compliance_update()
    b.note("STEP 1b OFFLINE on node 4, then resolved by its next packet")
    timed("raise OFFLINE node 4", v.offline(4, 780), ["OFFLINE:4"])
    v.compliance_update()
    timed("clear OFFLINE node 4", v.packet(4, "WORN", 80), [])
    v.compliance_update()
    b.note("STEP 1c COUNTER_ANOMALY on node 2, resolved by reset-counter (COUNTER_RESET scope node 2)")
    timed("raise COUNTER_ANOMALY node 2", b.send("COUNTER_ANOMALY", node_id=2, detail={"received_counter": 5, "last_counter": 900}),
          ["COUNTER_ANOMALY:2"])
    timed("clear COUNTER_ANOMALY node 2", b.send("COUNTER_RESET", detail={"scope": "node", "node_id": 2}), [])
    b.note("STEP 2 stop HUB_STATUS and time the alert (a node heartbeat at +90 s must not reset the silence)")
    s_arr, _ = v.status(all_worn)
    timed("HUB_STATUS sent (no alert)", (s_arr,), [])
    b.note("last HUB_STATUS arrival %s; now silent" % show_time(s_arr))
    hb_sent = False
    t_end = s_arr + 200
    t_alarm = None
    while time.time() < t_end:
        if not hb_sent and time.time() - s_arr >= 90:
            v.packet(1, "WORN", 79, pkt="HEARTBEAT")
            hb_sent = True
            b.note("node 1 HEARTBEAT at +%.1f s" % (time.time() - s_arr))
        s = b.seen()
        if s and "HUB_SILENT" in s["report"].get("alerts", []):
            t_alarm = s["t"]
            break
        time.sleep(0.05)
    if not b.check(t_alarm is not None, "HUB_SILENT shown within 200 s of the last HUB_STATUS"):
        return
    lat = t_alarm - s_arr
    b.check(180.0 <= lat <= 185.0, "hub silence alert shown %.3f s after the last HUB_STATUS (pass 180..185 s)" % lat)
    b.check(hb_sent, "a node heartbeat during the silence did not hold the alert off")
    timed("clear HUB_SILENT by a HUB_STATUS", v.status(all_worn), [])


TCS = {"tc60": ("TC-60", tc60), "tc61": ("TC-61", tc61), "tc62": ("TC-62", tc62), "tc63": ("TC-63", tc63)}


def run_tc(cmd, a):
    tc, fn = TCS[cmd]
    random.seed(tc)
    try:
        b = Bench(tc, rehearsal=a.rehearsal, gw_port=a.gw_port, dash_port=a.dash_port)
    except Fail as e:
        print("ERROR: %s" % e)
        return 2
    try:
        fn(b)
    except Fail as e:
        b.check(False, "run stopped: %s" % e)
    except BaseException as e:                       # any crash: still record it, stop the browser and servers
        b.check(False, "run crashed: %r" % e)
        b.close()
        raise
    verdict = b.close()
    print("%s VERDICT %s  log %s" % (tc, verdict, b.path))
    for f in b.fails:
        print("  FAIL " + f)
    return 0 if verdict == "PASS" else 1


def cmd_result(a, root=None):
    """One summary_s8.csv row from an evidence log at --sha (default HEAD); refuses a log without the matching VERDICT."""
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
    if not re.search(r"(?m)^# sha=%s$" % re.escape(sha), text) or not re.search(r"(?m)^# mode=evidence$", text):
        print("ERROR: the log header is not an evidence run at %s: refused" % sha)
        return 2
    vs = [m.group(1) for m in (RE_VERDICT.search(l) for l in text.splitlines()) if m]
    if not vs or vs[-1] != a.result:
        print("ERROR: the log's VERDICT (%s) does not match the requested result %s: refused" % (vs[-1] if vs else "none", a.result))
        return 2
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write("# RESULT,%s,%s,%s\n" % (a.result, logger.now_iso(), a.note or ""))
    logger.append_summary(a.tc, a.result, sprint=SPRINT, sha=sha, root=base)
    print("row %s,%s,%s,%s added" % (a.tc, SPRINT, sha, a.result))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in TCS:
        p = sub.add_parser(c)
        p.add_argument("--rehearsal", action="store_true")
        p.add_argument("--gw-port", type=int, default=18080)
        p.add_argument("--dash-port", type=int, default=18090)
    p = sub.add_parser("result")
    p.add_argument("--tc", required=True, choices=[t for t, _ in TCS.values()])
    p.add_argument("--result", required=True, choices=("PASS", "FAIL", "BLOCKED"))
    p.add_argument("--sha")
    p.add_argument("--note")
    a = ap.parse_args(argv)
    if a.cmd == "result":
        return cmd_result(a)
    return run_tc(a.cmd, a)


if __name__ == "__main__":
    sys.exit(main())
