"""Demo hubs: one thread per kit in <runtime folder>/demo_tokens.json posts uplink messages over HTTP like a real hub
(token header, hub_seq from 0 at HUB_BOOT, HUB_STATUS every 60 s, retry on failure). DEMO DATA, not evidence.

  py manage.py simulate [--url http://127.0.0.1:8000/uplink] [--kits 1,2,3]
Random story per kit: nodes taken off and put back (some longer than the mistake threshold), a node going offline,
battery slowly going down, now and then a sensor fault or a counter anomaly.
"""
import http.client
import json
import random
import threading
import time
import urllib.parse

from django.conf import settings
from django.core.management.base import BaseCommand


class Hub:
    def __init__(self, vest_id, token, url, log):
        self.vid, self.token, self.log = vest_id, token, log
        u = urllib.parse.urlparse(url)
        self.host, self.port, self.path = u.hostname, u.port or 80, u.path or "/uplink"
        self.seq = -1
        self.t0 = time.monotonic()
        self.nodes = {n: {"state": "WORN", "battery": random.randint(55, 100), "flags": 0} for n in range(1, 6)}
        self.compliant = None
        self.rng = random.Random(vest_id * 7919)

    def post(self, m):
        self.seq = 0 if m["msg_type"] == "HUB_BOOT" else self.seq + 1
        m.update(vest_id=self.vid, hub_seq=self.seq)
        t_gen = time.monotonic()
        delay = 1.0
        while True:
            m["age_ms"] = int((time.monotonic() - t_gen) * 1000)
            try:
                c = http.client.HTTPConnection(self.host, self.port, timeout=2)
                c.request("POST", self.path, body=json.dumps(m),
                          headers={"Content-Type": "application/json", "X-PPE-Token": self.token})
                code = c.getresponse().status
                c.close()
                if 200 <= code < 300:
                    return
                self.log("vest %d: HTTP %d for %s" % (self.vid, code, m["msg_type"]))
            except OSError as e:
                self.log("vest %d: %r, retry" % (self.vid, e))
            time.sleep(delay)
            delay = min(delay * 2, 30)

    def packet(self, n, pkt="EVENT"):
        nd = self.nodes[n]
        flags = (0x60 if pkt == "EVENT" else 0x40) | (0x08 if nd["battery"] <= 20 else 0) | nd["flags"]
        self.post({"msg_type": "PACKET", "node_id": n, "state": nd["state"], "pkt_type": pkt, "battery": nd["battery"],
                   "flags": flags, "counter": self.rng.randint(1, 10 ** 6)})

    def compliance(self):
        bad = [n for n, nd in sorted(self.nodes.items()) if nd["state"] != "WORN"]
        if (not bad) != self.compliant:
            self.compliant = not bad
            self.post({"msg_type": "COMPLIANCE", "state": "COMPLIANT" if not bad else "NON_COMPLIANT", "detail": {"nodes_not_ok": bad}})

    def status(self):
        self.post({"msg_type": "HUB_STATUS", "detail": {
            "uptime_s": int(time.monotonic() - self.t0),
            "nodes": [{"node_id": n, "state": nd["state"], "battery": nd["battery"],
                       "flags": 0x40 | (0x08 if nd["battery"] <= 20 else 0) | nd["flags"], "last_seen_age_s": self.rng.randint(1, 40)}
                      for n, nd in sorted(self.nodes.items())],
            "diag": {"rx_total": 0, "drop_len": 0, "drop_ver": 0, "drop_vest": 0, "drop_node": 0, "drop_state": 0,
                     "scan_quiet_60s": 0, "nodes": [{"node_id": n, "hmac_fail": 0, "dup_count": 0, "replay_count": 0,
                                                     "gap_count": 0, "accepted": 0} for n in range(1, 6)]},
            "buffer_fill": 0, "dropped": 0, "superseded": 0}})

    def run(self):
        r = self.rng
        self.post({"msg_type": "HUB_BOOT", "detail": {"reset_reason": "POWERON", "fw": "demo-sim"}})
        for n in range(1, 6):
            self.packet(n)
        self.compliance()
        self.status()
        last_status = time.monotonic()
        put_back = {}                           # node -> monotonic time to put it back on
        while True:
            time.sleep(r.uniform(3, 8))
            now = time.monotonic()
            for n, t in list(put_back.items()):
                if now >= t:
                    del put_back[n]
                    self.nodes[n].update(state="WORN", flags=0)
                    self.packet(n)
                    self.compliance()
            x = r.random()
            if x < 0.07 and len(put_back) < 2:
                n = r.choice([k for k in self.nodes if k not in put_back])
                self.nodes[n]["state"] = "NOT_WORN"
                self.packet(n)
                self.compliance()
                put_back[n] = now + r.choice([12, 20, 45, 70, 90])        # some longer than the 30 s demo threshold
            elif x < 0.085 and not put_back:
                n = r.randint(1, 5)
                self.nodes[n]["state"] = "OFFLINE"
                self.post({"msg_type": "NODE_OFFLINE", "node_id": n, "state": "OFFLINE", "detail": {"last_seen_age_s": 780}})
                self.compliance()
                put_back[n] = now + r.uniform(20, 40)
            elif x < 0.09:
                n = r.randint(1, 5)
                self.post({"msg_type": "COUNTER_ANOMALY", "node_id": n, "detail": {"received_counter": 5, "last_counter": 900}})
                self.post({"msg_type": "COUNTER_RESET", "detail": {"scope": "node", "node_id": n}}) if r.random() < 0.5 else None
            elif x < 0.10 and not put_back:
                n = r.choice([1, 2])
                self.nodes[n].update(state="NOT_WORN", flags=0x04)            # FSR sensor fault: node reports NOT_WORN
                self.packet(n)
                self.compliance()
                put_back[n] = now + 15
            elif x < 0.45:
                n = r.randint(1, 5)
                if self.nodes[n]["state"] == "WORN":
                    self.nodes[n]["battery"] = max(5, self.nodes[n]["battery"] - r.randint(0, 3))
                    self.packet(n, pkt="HEARTBEAT")
            if now - last_status >= 60:
                self.status()
                last_status = now


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, p):
        p.add_argument("--url", default="http://127.0.0.1:8000/uplink")
        p.add_argument("--kits", default="")

    def handle(self, *args, **o):
        tokens = json.loads((settings.VAR_DIR / "demo_tokens.json").read_text(encoding="utf-8"))
        want = {s.strip() for s in o["kits"].split(",") if s.strip()} or set(tokens)
        lock = threading.Lock()

        def log(s):
            with lock:
                self.stdout.write(s)
        for vid, tok in sorted(tokens.items()):
            if vid in want:
                threading.Thread(target=Hub(int(vid), tok, o["url"], log).run, daemon=True).start()
                time.sleep(0.5)
        self.stdout.write("simulating vests %s -> %s (Ctrl+C to stop)" % (", ".join(sorted(want)), o["url"]))
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
