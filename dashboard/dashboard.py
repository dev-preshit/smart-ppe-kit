#!/usr/bin/env python3
"""Smart PPE dashboard (S8, SRS FR-60..63). Python standard library only.

Data source: the JSONL log of the gateway (tools/gateway_stub.py --log X.gw.jsonl). The dashboard follows that file
(reads it from the start, then new lines every 0.2 s) and uses only records the gateway stored (stored=true, schema not
"invalid"). The gateway stamps each message on arrival ("arrival", PC wall clock); event time = arrival - age_ms (FR-61).

  py tools/gateway_stub.py --port 8080 --log run.gw.jsonl --token-file C:\\keys\\gw_token.txt     # the hub posts here
  py dashboard/dashboard.py --gateway-log run.gw.jsonl [--port 8090]                               # then open http://127.0.0.1:8090/

Page: dashboard/index.html, polls GET /api/state every 1 s. With ?report=1 the page posts what it rendered to
POST /api/seen (test evidence, S8 driver tools/s8_bench.py); the server keeps the newest report and its PC time.

Rules (S8 technical details, docs in dashboard/README.md):
  - node fields: state, battery % (255 = n/a), low battery = LOW_BATT flag bit 3 (spec 3.1), last seen, online/offline.
    PACKET sets state/battery/flags and last seen = event time; HUB_STATUS sets them from detail.nodes with last seen =
    event time - last_seen_age_s; NODE_OFFLINE sets OFFLINE. "Newer" means generated later by the hub: higher
    (gateway epoch, hub_seq) (spec 10.2); a message that is not newer than the node's last update does not overwrite it.
    HUB_BOOT sets every node UNKNOWN (spec 8.2), keeps battery and last seen.
  - vest compliance: newest of COMPLIANCE (state), HUB_BOOT (NON_COMPLIANT, spec 10.1) and HUB_STATUS (all 5 WORN).
  - history: every stored message except HUB_STATUS, newest first by event time (ties: later arrival first), up to
    HISTORY_MAX. COMPLIANCE COMPLIANT is listed as COMPLIANCE_RESTORED (the hub sends COMPLIANCE only on a change).
  - alerts (FR-63): NOT_WORN:<n> and OFFLINE:<n> while the node is in that state; COUNTER_ANOMALY:<n> from a
    COUNTER_ANOMALY until a COUNTER_RESET for that node (or all) or the next PACKET of that node (its packets are
    accepted again); HUB_SILENT when no HUB_STATUS arrived for more than HUB_SILENT_S (counted from the last HUB_STATUS
    arrival, or from the dashboard start when none arrived yet), cleared by the next HUB_STATUS. Checked every 0.2 s.
"""
import argparse
import datetime
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "index.html")
NODES = (1, 2, 3, 4, 5)
ROLES = {1: "LEFT_BOOT", 2: "RIGHT_BOOT", 3: "LEFT_GLOVE", 4: "RIGHT_GLOVE", 5: "HELMET"}   # spec 3.2
FLAG_LOW_BATT = 0x08                                                                       # spec 3.1
HISTORY_MAX = 2000                                                                         # FR-62: at least 1000
HUB_SILENT_S = 180                                                                         # FR-63
POLL_S = 0.2


def fmt_time(t):
    """PC local time with milliseconds, the one format every time on the page uses."""
    if t is None:
        return "-"
    ms = int(round(t * 1000))
    return datetime.datetime.fromtimestamp(ms // 1000).strftime("%Y-%m-%d %H:%M:%S.") + "%03d" % (ms % 1000)


def parse_arrival(s):
    return datetime.datetime.fromisoformat(s).timestamp()


class Model:
    """Dashboard state built from gateway records. One lock; every change bumps version."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.version = 0
        self.start = clock()
        self.vest_id = None
        self.nodes = {n: {"state": "UNKNOWN", "battery": None, "flags": None, "last_seen": None, "updated": None}
                      for n in NODES}
        self.compliance = None          # (state, event_time)
        self.history = []               # dicts, newest first
        self.alerts = {}                # key -> raised wall time
        self.anomaly = set()            # node ids with an open COUNTER_ANOMALY
        self.last_status_arrival = None
        self.ingested = 0
        self.skipped = 0
        self.arrivals = 0               # order of ingest (history tie-break)
        self._order = (0, -1)           # (gateway epoch, hub_seq) of the message being applied

    # --- input -------------------------------------------------------------------------------------------------
    def ingest(self, rec):
        """One gateway JSONL record. Returns True when it was used."""
        msg = rec.get("msg")
        if not isinstance(msg, dict) or not rec.get("stored") or rec.get("schema") == "invalid" or "arrival" not in rec:
            if isinstance(msg, dict):
                with self.lock:
                    self.skipped += 1
            return False
        arrival = parse_arrival(rec["arrival"])
        age = msg.get("age_ms") if isinstance(msg.get("age_ms"), int) else 0
        ev = arrival - age / 1000.0
        order = (rec.get("epoch") or 0, msg.get("hub_seq") if isinstance(msg.get("hub_seq"), int) else -1)
        with self.lock:
            self.arrivals += 1
            self.ingested += 1
            self._order = order
            self._apply(msg, arrival, ev)
            self._alerts_locked()
            self.version += 1
        return True

    def _set_node(self, n, ev, **kw):
        nd = self.nodes.get(n)
        if nd is None or (nd["updated"] is not None and self._order < nd["updated"]):
            return
        nd.update(kw)
        nd["updated"] = self._order

    def _apply(self, m, arrival, ev):
        t = m.get("msg_type")
        n = m.get("node_id")
        self.vest_id = m.get("vest_id", self.vest_id)
        if t == "PACKET":
            self._set_node(n, ev, state=m.get("state"), battery=m.get("battery"), flags=m.get("flags"), last_seen=ev)
            self.anomaly.discard(n)
        elif t == "NODE_REBOOT":
            self._set_node(n, ev, state=m.get("state"))
        elif t == "NODE_OFFLINE":
            ls = (m.get("detail") or {}).get("last_seen_age_s")
            kw = {"state": "OFFLINE"}
            if isinstance(ls, int):
                kw["last_seen"] = ev - ls
            self._set_node(n, ev, **kw)
        elif t == "HUB_STATUS":
            self.last_status_arrival = arrival
            nodes = (m.get("detail") or {}).get("nodes") or []
            for e in nodes:
                ls = e.get("last_seen_age_s")
                self._set_node(e.get("node_id"), ev, state=e.get("state"), battery=e.get("battery"), flags=e.get("flags"),
                               last_seen=(ev - ls) if isinstance(ls, int) else None)
            if len(nodes) == 5:
                self._set_compliance("COMPLIANT" if all(e.get("state") == "WORN" for e in nodes) else "NON_COMPLIANT", ev)
        elif t == "HUB_BOOT":
            for nd in self.nodes.values():
                nd["state"] = "UNKNOWN"
                nd["updated"] = self._order
            self._set_compliance("NON_COMPLIANT", ev)
        elif t == "COMPLIANCE":
            self._set_compliance(m.get("state"), ev)
        elif t == "COUNTER_ANOMALY":
            if n in NODES:
                self.anomaly.add(n)
        elif t == "COUNTER_RESET":
            d = m.get("detail") or {}
            if d.get("scope") == "all":
                self.anomaly.clear()
            else:
                self.anomaly.discard(d.get("node_id"))
        if t != "HUB_STATUS":
            self._history(m, arrival, ev)

    def _set_compliance(self, state, ev):
        if self.compliance is None or self._order >= self.compliance[1]:
            self.compliance = (state, self._order)

    def _history(self, m, arrival, ev):
        t = m.get("msg_type")
        typ = t
        if t == "PACKET":
            typ = m.get("pkt_type") or "PACKET"
        elif t == "COMPLIANCE" and m.get("state") == "COMPLIANT":
            typ = "COMPLIANCE_RESTORED"
        d = m.get("detail") or {}
        state = m.get("state") or d.get("code") or d.get("scope") or ""
        node = m.get("node_id") if m.get("node_id") is not None else d.get("node_id")
        row = {"ev": ev, "arr": arrival, "k": self.arrivals, "seq": m.get("hub_seq"), "node": node, "type": typ,
               "state": state}
        # newest first: insert before the first row that is older (event time, then arrival order)
        h = self.history
        i = 0
        while i < len(h) and (h[i]["ev"], h[i]["k"]) > (ev, row["k"]):
            i += 1
        h.insert(i, row)
        del h[HISTORY_MAX:]

    # --- alerts ------------------------------------------------------------------------------------------------
    def _alerts_locked(self):
        now = self.clock()
        want = set()
        for n, nd in self.nodes.items():
            if nd["state"] in ("NOT_WORN", "OFFLINE"):
                want.add("%s:%d" % (nd["state"], n))
        for n in self.anomaly:
            want.add("COUNTER_ANOMALY:%d" % n)
        ref = self.last_status_arrival if self.last_status_arrival is not None else self.start
        if now - ref > HUB_SILENT_S:
            want.add("HUB_SILENT")
        changed = False
        for k in list(self.alerts):
            if k not in want:
                del self.alerts[k]
                changed = True
        for k in want:
            if k not in self.alerts:
                self.alerts[k] = now
                changed = True
        return changed

    def tick(self):
        """Time-based alerts (hub silence). Called every POLL_S."""
        with self.lock:
            if self._alerts_locked():
                self.version += 1

    # --- output ------------------------------------------------------------------------------------------------
    def snapshot(self):
        with self.lock:
            nodes = []
            for n in NODES:
                nd = self.nodes[n]
                b, f = nd["battery"], nd["flags"]
                st = nd["state"]
                nodes.append({
                    "node_id": n, "role": ROLES[n], "state": st,
                    "battery": "-" if b is None else ("n/a" if b == 255 else "%d %%" % b),
                    "low_batt": "-" if f is None else ("LOW" if f & FLAG_LOW_BATT else "ok"),
                    "last_seen": fmt_time(nd["last_seen"]),
                    "online": {"OFFLINE": "offline", "WORN": "online", "NOT_WORN": "online"}.get(st, "unknown"),
                })
            alerts = [{"key": k, "since": fmt_time(t)} for k, t in sorted(self.alerts.items())]
            hist = [{"time": fmt_time(r["ev"]), "arrival": fmt_time(r["arr"]), "seq": "" if r["seq"] is None else str(r["seq"]),
                     "node": "" if r["node"] is None else str(r["node"]), "type": r["type"], "state": r["state"]}
                    for r in self.history]
            return {"version": self.version, "vest_id": self.vest_id,
                    "compliance": self.compliance[0] if self.compliance else "UNKNOWN",
                    "nodes": nodes, "alerts": alerts, "history": hist,
                    "last_status": fmt_time(self.last_status_arrival), "ingested": self.ingested, "skipped": self.skipped,
                    "now": fmt_time(self.clock())}


class Follower(threading.Thread):
    """Reads the gateway JSONL from the start and then every POLL_S; feeds complete lines to the model."""

    def __init__(self, path, model):
        super().__init__(daemon=True)
        self.path, self.model, self.stop = path, model, False

    def run(self):
        pos, buf = 0, b""
        while not self.stop:
            try:
                with open(self.path, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            except OSError:
                chunk = b""
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    self.model.ingest(rec)
            self.model.tick()
            time.sleep(POLL_S)


class Handler(BaseHTTPRequestHandler):
    model = None
    seen = None          # newest page report: {"t": PC time, "report": {...}}
    seen_lock = threading.Lock()
    protocol_version = "HTTP/1.1"      # keep-alive: the page's 1 s polls reuse one connection

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, json.dumps(Handler.model.snapshot()).encode(), "application/json")
        if path == "/api/seen":
            with Handler.seen_lock:
                return self._send(200, json.dumps(Handler.seen).encode(), "application/json")
        self._send(404, b'{"error": "not found"}', "application/json")

    def do_POST(self):
        if self.path.split("?")[0] != "/api/seen":
            return self._send(404, b'{"error": "not found"}', "application/json")
        n = int(self.headers.get("Content-Length") or 0)
        t = time.time()
        try:
            rep = json.loads(self.rfile.read(n))
        except ValueError:
            return self._send(400, b'{"error": "json"}', "application/json")
        with Handler.seen_lock:
            Handler.seen = {"t": t, "report": rep}
        self._send(200, b'{"ok": true}', "application/json")

    def log_message(self, fmt, *args):
        pass


def make_server(gateway_log, host="127.0.0.1", port=8090, model=None):
    """Returns (server, model, follower). The caller runs server.serve_forever() and follower.start()."""
    model = model or Model()
    Handler.model = model
    Handler.seen = None
    srv = ThreadingHTTPServer((host, port), Handler)
    return srv, model, Follower(gateway_log, model)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gateway-log", required=True, help="the gateway stub JSONL log (tools/gateway_stub.py --log)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    a = ap.parse_args(argv)
    srv, model, fol = make_server(a.gateway_log, a.host, a.port)
    fol.start()
    print("dashboard on http://%s:%d/  reading %s" % (a.host, a.port, a.gateway_log))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
