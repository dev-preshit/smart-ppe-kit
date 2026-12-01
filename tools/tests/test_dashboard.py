"""Tests for dashboard/dashboard.py (S8, FR-60..63) and the result command of tools/s8_bench.py. No hardware, no browser."""
import datetime
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "dashboard"))
import dashboard as dash  # noqa: E402
import s8_bench  # noqa: E402

T0 = 1764470000.0      # a fixed PC time


def iso(t):
    return datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def rec(msg, t, epoch=1, stored=True, schema="ok"):
    return {"arrival": iso(t), "msg": msg, "epoch": epoch, "stored": stored, "schema": schema, "status": 200}


def boot(seq=0):
    return {"msg_type": "HUB_BOOT", "vest_id": 1, "hub_seq": seq, "age_ms": 0, "detail": {"reset_reason": "POWERON", "fw": "x"}}


def pkt(seq, n, state="WORN", batt=80, flags=0x60, age=0, pkt_type="EVENT"):
    return {"msg_type": "PACKET", "vest_id": 1, "hub_seq": seq, "age_ms": age, "node_id": n, "state": state,
            "pkt_type": pkt_type, "battery": batt, "flags": flags, "counter": 100 + seq}


def status(seq, states, ls=5, age=0):
    return {"msg_type": "HUB_STATUS", "vest_id": 1, "hub_seq": seq, "age_ms": age,
            "detail": {"uptime_s": 1, "nodes": [{"node_id": n, "state": s, "battery": 50, "flags": 0x40, "last_seen_age_s": ls}
                                                for n, s in zip(range(1, 6), states)],
                       "diag": {}, "buffer_fill": 0, "dropped": 0, "superseded": 0}}


class ModelCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(T0)
        self.m = dash.Model(clock=self.clock)
        self.m.ingest(rec(boot(), T0))

    def node(self, n):
        return self.m.snapshot()["nodes"][n - 1]

    def test_fmt_time_ms(self):
        self.assertEqual(dash.fmt_time(None), "-")
        self.assertTrue(dash.fmt_time(T0 + 0.9996).endswith(".000"))      # rounds into the next second, not ".1000"
        self.assertEqual(dash.fmt_time(T0 + 0.5)[-4:], ".500")
        self.assertEqual(dash.fmt_time(T0 + 0.5), s8_bench.show_time(T0 + 0.5))

    def test_event_time_is_arrival_minus_age(self):          # FR-61
        self.m.ingest(rec(pkt(1, 2, age=120000), T0 + 200))
        self.assertEqual(self.node(2)["last_seen"], dash.fmt_time(T0 + 80))
        h = self.m.snapshot()["history"][0]
        self.assertEqual((h["time"], h["arrival"], h["seq"]), (dash.fmt_time(T0 + 80), dash.fmt_time(T0 + 200), "1"))

    def test_node_fields(self):                               # FR-60
        self.m.ingest(rec(pkt(1, 1, "NOT_WORN", 15, 0x68), T0 + 1))
        self.m.ingest(rec(pkt(2, 5, "WORN", 255, 0x40, pkt_type="HEARTBEAT"), T0 + 2))
        self.assertEqual(self.node(1), {"node_id": 1, "role": "LEFT_BOOT", "state": "NOT_WORN", "battery": "15 %",
                                        "low_batt": "LOW", "last_seen": dash.fmt_time(T0 + 1), "online": "online"})
        self.assertEqual((self.node(5)["battery"], self.node(5)["low_batt"]), ("n/a", "ok"))
        self.assertEqual(self.node(3)["online"], "unknown")
        self.m.ingest(rec({"msg_type": "NODE_OFFLINE", "vest_id": 1, "hub_seq": 3, "age_ms": 0, "node_id": 1, "state": "OFFLINE",
                           "detail": {"last_seen_age_s": 780}}, T0 + 800))
        self.assertEqual((self.node(1)["state"], self.node(1)["online"], self.node(1)["last_seen"]),
                         ("OFFLINE", "offline", dash.fmt_time(T0 + 20)))

    def test_hub_status_sets_nodes_and_compliance(self):
        self.m.ingest(rec(status(1, ["WORN"] * 5, ls=7, age=2000), T0 + 10))
        self.assertEqual(self.node(4)["last_seen"], dash.fmt_time(T0 + 1))
        self.assertEqual(self.m.snapshot()["compliance"], "COMPLIANT")
        self.assertEqual(self.m.snapshot()["history"][0]["type"], "HUB_BOOT")     # HUB_STATUS not in the history

    def test_older_message_does_not_overwrite(self):
        self.m.ingest(rec(pkt(5, 1, "WORN"), T0 + 5))
        self.m.ingest(rec(pkt(4, 1, "NOT_WORN"), T0 + 6))     # retried late, generated earlier (lower hub_seq)
        self.assertEqual(self.node(1)["state"], "WORN")
        self.m.ingest(rec(boot(), T0 + 7, epoch=2))           # a new epoch is newer whatever its hub_seq
        self.m.ingest(rec(pkt(1, 1, "NOT_WORN"), T0 + 8, epoch=2))
        self.assertEqual(self.node(1)["state"], "NOT_WORN")

    def test_hub_boot_unknown_and_non_compliant(self):
        self.m.ingest(rec(status(1, ["WORN"] * 5), T0 + 1))
        self.m.ingest(rec(pkt(2, 1, "WORN", 33), T0 + 2))
        self.m.ingest(rec(boot(), T0 + 3, epoch=2))
        s = self.m.snapshot()
        self.assertEqual([n["state"] for n in s["nodes"]], ["UNKNOWN"] * 5)
        self.assertEqual(s["nodes"][0]["battery"], "33 %")
        self.assertEqual(s["compliance"], "NON_COMPLIANT")
        self.assertEqual(s["alerts"], [])

    def test_skips_unstored_invalid_and_duplicates(self):
        self.m.ingest(rec(pkt(1, 1), T0 + 1, stored=False))
        self.m.ingest(rec(pkt(2, 1), T0 + 1, schema="invalid"))
        self.assertFalse(self.m.ingest({"arrival": iso(T0), "status": 401, "auth": "fail"}))
        s = self.m.snapshot()
        self.assertEqual((s["ingested"], s["skipped"], s["nodes"][0]["state"]), (1, 2, "UNKNOWN"))

    def test_history_newest_first_restored_and_cap(self):    # FR-62
        self.m.ingest(rec(pkt(1, 1, age=0), T0 + 10))
        self.m.ingest(rec(pkt(2, 2, age=8000), T0 + 11))     # buffered: event at T0+3, older than seq 1
        self.m.ingest(rec({"msg_type": "COMPLIANCE", "vest_id": 1, "hub_seq": 3, "age_ms": 0, "state": "COMPLIANT",
                           "detail": {"nodes_not_ok": []}}, T0 + 12))
        h = self.m.snapshot()["history"]
        self.assertEqual([r["seq"] for r in h], ["3", "1", "2", "0"])
        self.assertEqual((h[0]["type"], h[0]["state"]), ("COMPLIANCE_RESTORED", "COMPLIANT"))
        for i in range(4, 2100):
            self.m.ingest(rec(pkt(i, 1 + i % 5, "WORN" if i % 2 else "NOT_WORN"), T0 + 12 + i * 0.01))
        h = self.m.snapshot()["history"]
        self.assertEqual(len(h), dash.HISTORY_MAX)
        self.assertGreaterEqual(dash.HISTORY_MAX, 1000)
        self.assertEqual(h[0]["seq"], "2099")

    def test_alerts_raise_and_clear(self):                   # FR-63
        a = lambda: [x["key"] for x in self.m.snapshot()["alerts"]]  # noqa: E731
        self.m.ingest(rec(pkt(1, 3, "NOT_WORN"), T0 + 1))
        self.assertEqual(a(), ["NOT_WORN:3"])
        self.m.ingest(rec(pkt(2, 3, "WORN"), T0 + 2))
        self.assertEqual(a(), [])
        self.m.ingest(rec({"msg_type": "NODE_OFFLINE", "vest_id": 1, "hub_seq": 3, "age_ms": 0, "node_id": 4,
                           "state": "OFFLINE", "detail": {"last_seen_age_s": 780}}, T0 + 3))
        self.assertEqual(a(), ["OFFLINE:4"])
        self.m.ingest(rec(pkt(4, 4, "WORN"), T0 + 4))
        self.assertEqual(a(), [])
        ca = {"msg_type": "COUNTER_ANOMALY", "vest_id": 1, "hub_seq": 5, "age_ms": 0, "node_id": 2,
              "detail": {"received_counter": 1, "last_counter": 9}}
        self.m.ingest(rec(ca, T0 + 5))
        self.assertEqual(a(), ["COUNTER_ANOMALY:2"])
        self.m.ingest(rec({"msg_type": "COUNTER_RESET", "vest_id": 1, "hub_seq": 6, "age_ms": 0,
                           "detail": {"scope": "node", "node_id": 1}}, T0 + 6))
        self.assertEqual(a(), ["COUNTER_ANOMALY:2"])          # other node: still open
        self.m.ingest(rec({"msg_type": "COUNTER_RESET", "vest_id": 1, "hub_seq": 7, "age_ms": 0,
                           "detail": {"scope": "all"}}, T0 + 7))
        self.assertEqual(a(), [])
        self.m.ingest(rec(dict(ca, hub_seq=8), T0 + 8))
        self.m.ingest(rec(pkt(9, 2, "WORN"), T0 + 9))         # its packets are accepted again
        self.assertEqual(a(), [])

    def test_hub_silence(self):
        a = lambda: [x["key"] for x in self.m.snapshot()["alerts"]]  # noqa: E731
        self.clock.t = T0 + 180.0
        self.m.tick()
        self.assertEqual(a(), [])                             # counted from the dashboard start: not more than 180 s
        self.m.ingest(rec(status(1, ["WORN"] * 5), T0 + 100))
        self.clock.t = T0 + 280.0
        self.m.tick()
        self.assertEqual(a(), [])
        self.m.ingest(rec(pkt(2, 1), T0 + 281))               # a packet does not count as HUB_STATUS
        self.clock.t = T0 + 280.25
        self.m.tick()
        self.assertEqual(a(), ["HUB_SILENT"])
        v = self.m.snapshot()["version"]
        self.m.tick()
        self.assertEqual(self.m.snapshot()["version"], v)      # no change, no new version
        self.m.ingest(rec(status(3, ["WORN"] * 5), T0 + 281))
        self.assertEqual(a(), [])


class ServerCase(unittest.TestCase):
    def test_page_state_and_seen(self):
        d = tempfile.mkdtemp()
        log = os.path.join(d, "gw.jsonl")
        with open(log, "w", encoding="utf-8") as f:
            f.write(json.dumps(rec(boot(), time.time())) + "\n")
        srv, model, fol = dash.make_server(log, "127.0.0.1", 0)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        fol.start()
        try:
            t_end = time.time() + 5
            while model.snapshot()["ingested"] < 1 and time.time() < t_end:
                time.sleep(0.05)
            with open(log, "a", encoding="utf-8") as f:          # followed after start
                f.write(json.dumps(rec(pkt(1, 2, "NOT_WORN"), time.time())) + "\n")
            while model.snapshot()["ingested"] < 2 and time.time() < t_end:
                time.sleep(0.05)
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", "/")
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn(b"/api/state", r.read())
            c.request("GET", "/api/state")                       # same connection: keep-alive
            s = json.loads(c.getresponse().read())
            self.assertEqual((s["ingested"], s["nodes"][1]["state"], [a["key"] for a in s["alerts"]]),
                             (2, "NOT_WORN", ["NOT_WORN:2"]))
            c.request("POST", "/api/seen", body=json.dumps({"version": 7}), headers={"Content-Type": "application/json"})
            self.assertEqual(c.getresponse().read(), b'{"ok": true}')
            c.request("GET", "/api/seen")
            self.assertEqual(json.loads(c.getresponse().read())["report"], {"version": 7})
            c.request("GET", "/nope")
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 404)
            c.close()
        finally:
            fol.stop = True
            srv.shutdown()


class ResultCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.sha = s8_bench.logger.git_sha7()
        self.dir = os.path.join(self.root, "test_logs", "S8")
        os.makedirs(self.dir)
        self.path = os.path.join(self.dir, "TC-60_%s.log" % self.sha)

    def write(self, mode="evidence", verdict="PASS"):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("# tc=TC-60\n# sha=%s\n# mode=%s\nx | VERDICT %s (0 failed checks)\n" % (self.sha, mode, verdict))

    def run_result(self, result="PASS"):
        import contextlib
        import io
        a = s8_bench.argparse.Namespace(tc="TC-60", result=result, sha=None, note=None)
        with contextlib.redirect_stdout(io.StringIO()):
            return s8_bench.cmd_result(a, root=self.root)

    def test_row_and_refusals(self):
        self.assertEqual(self.run_result(), 2)                   # no log
        self.write(mode="rehearsal (not evidence)")
        self.assertEqual(self.run_result(), 2)
        self.write(verdict="FAIL")
        self.assertEqual(self.run_result("PASS"), 2)
        self.write()
        self.assertEqual(self.run_result(), 0)
        self.assertEqual(self.run_result(), 2)                   # result already recorded
        with open(os.path.join(self.root, "test_logs", "summary_s8.csv"), encoding="utf-8") as f:
            rows = f.read().splitlines()
        self.assertEqual(rows[0], "TC,sprint,date,sha,result")
        self.assertTrue(rows[1].startswith("TC-60,S8,") and rows[1].endswith(",%s,PASS" % self.sha))


if __name__ == "__main__":
    unittest.main()
