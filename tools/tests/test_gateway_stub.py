"""Tests for tools/gateway_stub.py (SC-05, S7): token, de-dup on (epoch, hub_seq), fail / lose / delay modes, summary.
No hardware. Uses a real HTTP server on 127.0.0.1 with a random port."""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import gateway_stub as gws  # noqa: E402

TOKEN = "test-token-not-a-secret"


def boot(seq=0, age=0, rr="POWERON"):
    return {"msg_type": "HUB_BOOT", "vest_id": 1, "hub_seq": seq, "age_ms": age, "detail": {"reset_reason": rr, "fw": "hub=1"}}


def pkt(seq, age=0):
    return {"msg_type": "PACKET", "vest_id": 1, "hub_seq": seq, "age_ms": age, "node_id": 1, "state": "WORN",
            "pkt_type": "EVENT", "battery": 90, "flags": 96, "counter": 10 + seq}


class StubCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.log = os.path.join(self.dir, "gw.jsonl")
        self.st = gws.State(token=TOKEN, validator=gws.load_validator())
        self.srv = gws.make_server("127.0.0.1", 0, self.log, self.st)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, obj, token=TOKEN, path="/uplink"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json"}
        if token is not None:
            h[gws.TOKEN_HEADER] = token
        c.request("POST", path, body=json.dumps(obj).encode() if not isinstance(obj, bytes) else obj, headers=h)
        try:
            r = c.getresponse()
            return r.status, r.read()
        except (http.client.HTTPException, ConnectionError, OSError):
            return None, b""             # no answer (lost response)
        finally:
            c.close()

    def recs(self):
        return [json.loads(l) for l in open(self.log, encoding="utf-8")]


class TokenAndDedup(StubCase):
    def test_token_checked(self):
        self.assertEqual(self.post(boot(), token=None)[0], 401)
        self.assertEqual(self.post(boot(), token="wrong")[0], 401)
        self.assertEqual(self.post(boot())[0], 200)
        r = self.recs()
        self.assertEqual([x["auth"] for x in r], ["fail", "fail", "ok"])
        self.assertEqual([x["stored"] for x in r], [False, False, True])
        self.assertNotIn(TOKEN, open(self.log, encoding="utf-8").read())   # the token is never logged

    def test_duplicates_dropped_and_epochs_separate(self):
        self.assertEqual(self.post(boot())[0], 200)
        self.assertEqual(self.post(boot(age=300))[0], 200)       # retried HUB_BOOT (same event time): duplicate
        for s in (1, 2, 2, 3):                                    # seq 2 retried
            self.assertEqual(self.post(pkt(s))[0], 200)
        self.assertEqual(self.post(boot(rr="SW"))[0], 200)         # a real new boot: epoch 2, hub_seq restarts
        self.assertEqual(self.post(pkt(1))[0], 200)                # same hub_seq as epoch 1: stored again
        r = [x for x in self.recs() if "msg" in x]
        self.assertEqual([(x["epoch"], x["hub_seq"], x["dup"]) for x in r],
                         [(1, 0, False), (1, 0, True), (1, 1, False), (1, 2, False), (1, 2, True), (1, 3, False),
                          (2, 0, False), (2, 1, False)])
        s = gws.summarize(self.log)
        self.assertEqual(s["epochs"]["1"]["stored"], 4)
        self.assertEqual(s["epochs"]["1"]["missing"], [])
        self.assertEqual(s["epochs"]["1"]["dups_dropped"], 2)
        self.assertEqual(s["epochs"]["2"]["last"], 1)
        self.assertEqual(s["other"]["auth_fail"], 0)

    def test_boot_after_later_seq_is_a_new_epoch(self):
        self.post(boot()); self.post(pkt(1)); self.post(boot())   # same detail, but seq 1 was seen: a new boot
        self.assertEqual([x["epoch"] for x in self.recs()], [1, 1, 2])

    def test_gap_reported(self):
        self.post(boot()); self.post(pkt(1)); self.post(pkt(4))
        self.assertEqual(gws.summarize(self.log)["epochs"]["1"]["missing"], [2, 3])

    def test_bad_json(self):
        self.assertEqual(self.post(b"{not json")[0], 400)
        self.assertEqual(gws.summarize(self.log)["other"]["bad_json"], 1)

    def test_event_time_is_arrival_minus_age(self):
        self.post(boot(age=1234))
        r = self.recs()[0]
        self.assertEqual(r["event_mono_ms"], r["mono_ms"] - 1234)


class Modes(StubCase):
    def ctl(self, d):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/_ctl", body=json.dumps(d).encode())
        r = c.getresponse()
        out = (r.status, json.loads(r.read()))
        c.close()
        return out

    def test_fail_mode_stores_nothing(self):
        self.post(boot())
        self.assertEqual(self.ctl({"mode": "fail"})[0], 200)
        self.assertEqual(self.post(pkt(1))[0], 503)
        self.ctl({"mode": "ok"})
        self.assertEqual(self.post(pkt(1))[0], 200)
        s = gws.summarize(self.log)
        self.assertEqual(s["other"]["fail_503"], 1)
        self.assertEqual(s["epochs"]["1"]["stored"], 2)

    def test_lost_response_then_retry_is_stored_once(self):
        self.post(boot())
        self.ctl({"lose": 1})
        self.assertIsNone(self.post(pkt(1))[0])                   # stored, no answer
        self.assertEqual(self.post(pkt(1))[0], 200)               # the hub retries: duplicate, answered
        self.assertEqual(self.post(pkt(2))[0], 200)
        s = gws.summarize(self.log)
        self.assertEqual(s["epochs"]["1"]["stored"], 3)
        self.assertEqual(s["epochs"]["1"]["dups_dropped"], 1)
        self.assertEqual(s["other"]["lost"], 1)

    def test_bad_ctl(self):
        self.assertEqual(self.ctl({"mode": "nope"})[0], 400)

    def test_schema_result_recorded(self):
        self.post(boot())
        bad = pkt(1); bad["battery"] = 101
        self.post(bad)
        r = [x for x in self.recs() if "msg" in x]
        if self.st.validator is None:
            self.assertEqual({x["schema"] for x in r}, {"unchecked"})
        else:
            self.assertEqual([x["schema"] for x in r], ["ok", "invalid"])


class Cli(unittest.TestCase):
    def test_refuses_existing_log(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "x.jsonl")
        open(p, "w").close()
        self.assertEqual(gws.main(["--log", p, "--port", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
