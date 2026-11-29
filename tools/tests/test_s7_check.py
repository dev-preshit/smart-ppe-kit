"""Tests for tools/s7_check.py (TC-50, TC-51, TC-52, TC-54 analyzer). Synthetic hub logs and gateway records only."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import s7_check as sc  # noqa: E402


def files(serial_lines, gw_recs):
    d = tempfile.mkdtemp()
    s, g = os.path.join(d, "hub.log"), os.path.join(d, "gw.jsonl")
    with open(s, "w", encoding="utf-8") as f:
        f.write("# tc=test\n")
        for l in serial_lines:
            f.write("2026-11-29T10:00:00.000 | %s\n" % l)
    with open(g, "w", encoding="utf-8") as f:
        for r in gw_recs:
            f.write(json.dumps(r) + "\n")
    return s, g


def boot_line(rr=1, t=10):
    return "MSG msg_type=HUB_BOOT vest_id=1 reset_reason=%d fw=s5-hub-logic t_ms=%d hub_seq=0" % (rr, t)


def pkt_line(seq, ctr, t, node=1, state="WORN"):
    return ("MSG msg_type=PACKET vest_id=1 node_id=%d state=%s pkt_type=EVENT battery=90 flags=96 counter=%d t_ms=%d hub_seq=%d"
            % (node, state, ctr, t, seq))


def boot_json(rr="POWERON"):
    return {"msg_type": "HUB_BOOT", "vest_id": 1, "hub_seq": 0, "age_ms": 0, "detail": {"reset_reason": rr, "fw": "hub=1"}}


def pkt_json(seq, ctr, node=1, state="WORN"):
    return {"msg_type": "PACKET", "vest_id": 1, "hub_seq": seq, "age_ms": 5, "node_id": node, "state": state, "pkt_type": "EVENT",
            "battery": 90, "flags": 96, "counter": ctr}


def rec(msg, epoch, mono=0, stored=True, dup=False, status=200, schema="ok"):
    return {"mono_ms": mono, "epoch": epoch, "hub_seq": msg["hub_seq"], "stored": stored, "dup": dup, "status": status,
            "schema": schema, "auth": "ok", "msg": msg}


def status_json(seq, uptime, dropped=0, superseded=0):
    nodes = [{"node_id": i, "state": "WORN", "battery": 90, "flags": 64, "last_seen_age_s": 1} for i in range(1, 6)]
    dn = [{"node_id": i, "hmac_fail": 0, "dup_count": 0, "replay_count": 0, "gap_count": 0, "accepted": 1} for i in range(1, 6)]
    diag = {"rx_total": 1, "drop_len": 0, "drop_ver": 0, "drop_vest": 0, "drop_node": 0, "drop_state": 0, "scan_quiet_60s": 0, "nodes": dn}
    return {"msg_type": "HUB_STATUS", "vest_id": 1, "hub_seq": seq, "age_ms": 0,
            "detail": {"uptime_s": uptime, "nodes": nodes, "diag": diag, "buffer_fill": 0, "dropped": dropped, "superseded": superseded}}


class Tc50(unittest.TestCase):
    def build(self, mutate=None, lose=True):
        ser = [boot_line()] + [pkt_line(i, 100 + i, 100 * i) for i in range(1, 4)]
        ser += [boot_line(3)] + [pkt_line(1, 200, 50)]
        gw = [rec(boot_json(), 1)]
        for i in range(1, 4):
            gw.append(rec(pkt_json(i, 100 + i), 1, status="lost" if (lose and i == 2) else 200))
            if lose and i == 2:
                gw.append(rec(pkt_json(i, 100 + i), 1, stored=False, dup=True))
        gw += [rec(boot_json("SW"), 2), rec(pkt_json(1, 200), 2)]
        if mutate:
            mutate(gw)
        return files(ser, gw)

    def test_pass(self):
        s, g = self.build()
        self.assertEqual(sc.main(["tc50", "--serial", s, "--gateway", g, "--events", "6"]), 0)

    def test_field_mismatch_fails(self):
        def m(gw): gw[1]["msg"]["counter"] = 999
        s, g = self.build(m)
        self.assertEqual(sc.main(["tc50", "--serial", s, "--gateway", g, "--events", "6"]), 1)

    def test_stored_twice_fails(self):
        def m(gw): gw.insert(2, rec(pkt_json(1, 101), 1))
        s, g = self.build(m)
        self.assertEqual(sc.main(["tc50", "--serial", s, "--gateway", g, "--events", "6"]), 1)

    def test_no_lost_response_fails(self):
        s, g = self.build(lose=False)
        self.assertEqual(sc.main(["tc50", "--serial", s, "--gateway", g, "--events", "6"]), 1)

    def test_detail_fields_compared(self):
        m = {"type": "COMPLIANCE", "seq": 4, "t_ms": 1, "f": {"vest_id": "1", "state": "NON_COMPLIANT", "nodes_not_ok": "[2,5]"}}
        j = {"msg_type": "COMPLIANCE", "vest_id": 1, "hub_seq": 4, "state": "NON_COMPLIANT", "detail": {"nodes_not_ok": [2, 5]}}
        self.assertEqual(sc.compare(m, j), [])
        j["detail"]["nodes_not_ok"] = [2]
        self.assertEqual(sc.compare(m, j), ["detail.nodes_not_ok"])
        m = {"type": "HUB_BOOT", "seq": 0, "t_ms": 1, "f": {"vest_id": "1", "reset_reason": "6", "fw": "x"}}
        self.assertEqual(sc.compare(m, {"msg_type": "HUB_BOOT", "vest_id": 1, "hub_seq": 0, "detail": {"reset_reason": "TASK_WDT"}}), [])


class Tc51(unittest.TestCase):
    def test_schema_and_gaps(self):
        s, g = files([], [rec(boot_json(), 1), rec(pkt_json(1, 1), 1), rec(pkt_json(2, 2), 1)])
        self.assertEqual(sc.main(["tc51", "--gateway", g]), 0)
        s, g = files([], [rec(boot_json(), 1), rec(pkt_json(2, 2), 1)])
        self.assertEqual(sc.main(["tc51", "--gateway", g]), 1)
        s, g = files([], [rec(boot_json(), 1), rec(pkt_json(1, 1), 1, schema="unchecked")])
        self.assertEqual(sc.main(["tc51", "--gateway", g]), 1)


class Tc54(unittest.TestCase):
    def run_with(self, gaps):
        gw, t = [rec(boot_json(), 1)], 0
        for i, gap in enumerate(gaps):
            t += gap
            gw.append(rec(status_json(i + 1, 60 * (i + 1)), 1, mono=t))
        _, g = files([], gw)
        return sc.main(["tc54", "--gateway", g])

    def test_intervals(self):
        self.assertEqual(self.run_with([60000] * 11), 0)
        self.assertEqual(self.run_with([60000] * 5 + [63500] + [60000] * 5), 1)
        self.assertEqual(self.run_with([60000] * 10), 1)          # only 10 messages


class Tc52(unittest.TestCase):
    """Outage from t=1000 to 200000 ms with 130 events and 2 HUB_STATUS, then a restore; the hub kept 100."""

    def build(self, waits=(1000, 2000, 4000, 8000, 16000, 30000, 30000), tamper=None):
        ser, hub = [boot_line(t=10)], [("HUB_BOOT", 0, 10)]
        seq = 1
        for i in range(130):
            t = 1000 + i * 1000
            if i == 60:
                ser.append("MSG msg_type=HUB_STATUS vest_id=1 t_ms=%d hub_seq=%d" % (t, seq)); hub.append(("HUB_STATUS", seq, t)); seq += 1
            ser.append(pkt_line(seq, 1000 + i, t)); hub.append(("PACKET", seq, t)); seq += 1
        ser.append("MSG msg_type=HUB_STATUS vest_id=1 t_ms=%d hub_seq=%d" % (150000, seq)); hub.append(("HUB_STATUS", seq, 150000)); seq += 1
        t = 1000
        for w in waits:
            ser.append("UPL fail seq=1 type=PACKET code=-1 took_ms=3 fill=100 retry_in_ms=%d t_ms=%d" % (w, t)); t += w
        # the buffer: first status (seq 61) superseded by seq 132; 131 left for 100 places: the oldest 31 are dropped
        held = [h for h in hub[1:] if h[1] != 61][31:]
        after_seq = seq
        ser.append("MSG msg_type=HUB_STATUS vest_id=1 t_ms=%d hub_seq=%d" % (260000, after_seq))
        gw = [rec(boot_json(), 1)]
        for typ, s_, _ in held:
            gw.append(rec(pkt_json(s_, 1000 + s_) if typ == "PACKET" else status_json(s_, 150), 1))
            ser.append("UPL ok seq=%d type=%s code=200 took_ms=40 fill=1 t_ms=250000" % (s_, typ))
        gw.append(rec(status_json(after_seq, 260, dropped=31, superseded=1), 1))
        if tamper:
            tamper(gw, ser)
        return files(ser, gw)

    def args(self, s, g, events="130"):
        return ["tc52", "--serial", s, "--gateway", g, "--outage-start", "1000", "--outage-end", "200000", "--events", events]

    def test_pass(self):
        s, g = self.build()
        self.assertEqual(sc.main(self.args(s, g)), 0)

    def test_wrong_backoff_fails(self):
        s, g = self.build(waits=(1000, 1000, 2000))
        self.assertEqual(sc.main(self.args(s, g)), 1)

    def test_wrong_dropped_count_fails(self):
        def t(gw, ser): gw[-1]["msg"]["detail"]["dropped"] = 30
        s, g = self.build(tamper=t)
        self.assertEqual(sc.main(self.args(s, g)), 1)

    def test_out_of_order_fails(self):
        def t(gw, ser): gw[2], gw[3] = gw[3], gw[2]
        s, g = self.build(tamper=t)
        self.assertEqual(sc.main(self.args(s, g)), 1)

    def test_newer_missing_fails(self):
        def t(gw, ser): del gw[50]
        s, g = self.build(tamper=t)
        self.assertEqual(sc.main(self.args(s, g)), 1)

    def test_slow_post_fails(self):
        def t(gw, ser): ser.append("UPL fail seq=5 type=PACKET code=-11 took_ms=4100 fill=100 retry_in_ms=1000 t_ms=1")
        s, g = self.build(tamper=t)
        self.assertEqual(sc.main(self.args(s, g)), 1)


def fault_json(seq, code):
    return {"msg_type": "HUB_FAULT", "vest_id": 1, "hub_seq": seq, "age_ms": 0, "detail": {"code": code}}


class Uplink(unittest.TestCase):
    """s7_check uplink: last boot complete at the gateway, --expect messages stored; earlier boots may lose a tail."""

    def run_it(self, ser, gw, expect=()):
        s, g = files(ser, gw)
        argv = ["uplink", "--serial", s, "--gateway", g]
        for e in expect:
            argv += ["--expect", e]
        return sc.main(argv)

    def base(self):
        ser = [boot_line()] + [pkt_line(1, 100, 100), pkt_line(2, 101, 200)]            # boot 1: seq 2 lost at the reset
        ser += [boot_line(3), "MSG msg_type=HUB_FAULT vest_id=1 code=WDT_RESET t_ms=30 hub_seq=1", pkt_line(2, 300, 60)]
        gw = [rec(boot_json(), 1), rec(pkt_json(1, 100), 1),
              rec(boot_json("SW"), 2), rec(fault_json(1, "WDT_RESET"), 2), rec(pkt_json(2, 300), 2)]
        return ser, gw

    def test_pass_with_lost_tail_of_an_earlier_boot(self):
        ser, gw = self.base()
        self.assertEqual(self.run_it(ser, gw, ["HUB_BOOT", "HUB_FAULT:code=WDT_RESET"]), 0)

    def test_missing_message_of_the_last_boot_fails(self):
        ser, gw = self.base()
        self.assertEqual(self.run_it(ser, gw[:-1]), 1)

    def test_missing_expected_fails(self):
        ser, gw = self.base()
        self.assertEqual(self.run_it(ser, gw, ["HUB_FAULT:code=GUARD"]), 1)

    def test_field_mismatch_fails(self):
        ser, gw = self.base()
        gw[-1]["msg"]["counter"] = 301
        self.assertEqual(self.run_it(ser, gw), 1)

    def test_capture_without_restart_needs_every_message(self):
        ser = [pkt_line(5, 100, 100), pkt_line(6, 101, 200)]                         # hub already running
        gw = [rec(pkt_json(4, 99), 1), rec(pkt_json(5, 100), 1), rec(pkt_json(6, 101), 1)]   # seq 4 = backlog
        self.assertEqual(self.run_it(ser, gw), 0)
        self.assertEqual(self.run_it(ser, gw[:2]), 1)                                 # seq 6 missing

    def test_schema_failure_fails(self):
        ser, gw = self.base()
        gw[1]["schema"] = "bad"
        self.assertEqual(self.run_it(ser, gw), 1)


if __name__ == "__main__":
    unittest.main()
