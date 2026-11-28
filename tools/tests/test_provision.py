"""Unit tests of tools/provision.py (SC-01) with a fake board: command order, key handling, read-back check. No hardware."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import provision as pv


class FakeBoard:
    """Answers like the firmware: prov <field> <value> -> OK, prov show -> PROV line from the stored values."""

    def __init__(self, role, asleep_polls=0, refuse=None):
        self.role, self.asleep, self.refuse = role, asleep_polls, refuse or set()
        self.store, self.sent, self.pending = {}, [], []
        self.closed = 0
        self.sent_packets = 0

    def show_line(self):
        s = self.store
        if self.role == "node":
            # like the firmware after the restart: last used counter = baseline, the next block is reserved at once
            b = int(s["baseline"]) if "baseline" in s else None
            return ("PROV role=node node=%s vest=%s key=%s settle_ms=%s grace_s=%s heartbeat_s=%s ceil=%s cfg_ok=1 run=active counter=%s"
                    % (s.get("node", 0), s.get("vest", 0), "set" if "key" in s else "not set", s.get("settle", "0(default)"),
                       s.get("grace", "25(default)"), s.get("hb", "360(default)"), "0(none)" if b is None else b + 64,
                       0 if b is None else b + self.sent_packets))
        return ("PROV role=hub vest=%s key=%s ssid=%s pass=%s gw=%s token=%s hb_s=%s margin_s=%s"
                % (s.get("vest", 0), "set" if "key" in s else "not set", s.get("ssid", "(not set)"), "set" if "pass" in s else "not set",
                   s.get("gw", "not set"), "set" if "token" in s else "not set", s.get("hb", "360(default)"), s.get("margin", "60(default)")))

    # Port interface used by provision.py
    def write_line(self, line):
        self.sent.append(line)
        parts = line.split(" ", 2)
        if line == "prov show":
            if self.asleep > 0:
                self.asleep -= 1
                return
            self.pending.append(self.show_line())
        elif parts[0] == "prov" and len(parts) == 3:
            if parts[1] in self.refuse:
                self.pending.append("ERR %s out of range (no change)" % parts[1])
            else:
                self.store[parts[1]] = parts[2]
                self.pending.append("OK prov %s" % parts[1])
        elif line.startswith("reset-counter"):
            self.pending.append("OK reset-counter")
        elif line == "factory-reset CONFIRM":
            self.store.clear()
            self.pending.append("OK factory-reset")
        else:
            self.pending.append("ERR unknown command")

    def read_line(self, until):
        return self.pending.pop(0) if self.pending else None

    def close(self):
        self.closed += 1


def args(**kw):
    base = dict(port="X", role="node", node=None, vest=None, settle=None, grace=None, hb=None, baseline=None, margin=None, ssid=None,
                gw=None, pass_value=None, pass_file=None, token_value=None, token_file=None, key_file=None, test_key=False, show=False,
                raw=None, reset_counter=None, factory_reset=False, yes=False, wait=2, log=None)
    base.update(kw)
    return type("A", (), base)()


class Quiet:
    def out(self, l): pass
    def inp(self, l): pass
    def note(self, l): self.last = l


class TestProvision(unittest.TestCase):
    def setUp(self):
        pv.time.sleep = lambda s: None   # no real waiting in unit tests

    def test_node_order_key_last_and_read_back(self):
        b = FakeBoard("node")
        rc = pv.run(args(node=3, vest=1, grace=10, hb=60, baseline=0, test_key=True), b, Quiet())
        self.assertEqual(rc, 0)
        writes = [l for l in b.sent if l != "prov show"]
        self.assertEqual([l.split()[1] for l in writes], ["node", "vest", "grace", "hb", "baseline", "key"])
        self.assertEqual(b.store["key"], "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")

    def test_hub_order_and_secrets_hidden_in_output(self):
        d = tempfile.mkdtemp()
        kf = os.path.join(d, "k.key")
        with open(kf, "wb") as f:
            f.write(bytes(range(0x40, 0x60)))
        log = pv.Log(None)
        b = FakeBoard("hub")
        buf = io.StringIO()
        with redirect_stdout(buf):
            port_log = log
            b_write = b.write_line
            b.write_line = lambda line: (port_log.out(pv.mask(line)), b_write(line))
            rc = pv.run(args(role="hub", vest=1, hb=60, margin=30, ssid="lab", gw="192.168.1.10:8080", pass_value="secretpw1",
                             token_value="tok123", key_file=kf), b, log)
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertNotIn("404142", out)
        self.assertNotIn("secretpw1", out)
        self.assertNotIn("tok123", out)
        self.assertIn("prov key <hidden>", out)
        writes = [l.split()[1] for l in b.sent if l != "prov show"]
        self.assertEqual(writes, ["vest", "ssid", "pass", "gw", "token", "hb", "margin", "key"])

    def test_refused_value_stops_before_the_key(self):
        b = FakeBoard("node", refuse={"grace"})
        with self.assertRaises(pv.ProvError):
            pv.run(args(node=1, vest=1, grace=121, test_key=True), b, Quiet())
        self.assertNotIn("key", b.store)

    def test_read_back_mismatch_is_reported(self):
        b = FakeBoard("node")
        orig = b.write_line

        def lossy(line):
            orig(line)
            if line.startswith("prov hb"):
                b.store.pop("hb")            # the board forgets a value (not persisted)
        b.write_line = lossy
        self.assertEqual(pv.run(args(node=1, vest=1, hb=60, test_key=True), b, Quiet()), 4)

    def test_baseline_is_checked_on_the_counter_not_the_moved_ceiling(self):
        b = FakeBoard("node")
        b.sent_packets = 3                   # a few packets went out before the read-back: still the baseline
        self.assertEqual(pv.run(args(node=1, vest=1, baseline=1000, test_key=True), b, Quiet()), 0)
        b2 = FakeBoard("node")
        orig = b2.write_line

        def lost(line):
            orig(line)
            if line.startswith("prov baseline"):
                b2.store["baseline"] = "0"   # the board kept the old block: counter far below the baseline
        b2.write_line = lost
        self.assertEqual(pv.run(args(node=1, vest=1, baseline=1000, test_key=True), b2, Quiet()), 4)

    def test_sleeping_node_is_polled_and_owner_asked(self):
        b = FakeBoard("node", asleep_polls=2)
        q = Quiet()
        self.assertEqual(pv.run(args(show=True), b, q), 0)
        self.assertIn("tap RESET", q.last)

    def test_key_file_checks(self):
        d = tempfile.mkdtemp()
        good_hex = os.path.join(d, "hex.txt")
        with open(good_hex, "w") as f:
            f.write("00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f\n10 11 12 13 14 15 16 17 18 19 1a 1b 1c 1d 1e 1f\n")
        self.assertEqual(pv.read_key_file(good_hex), pv.TEST_KEY_HEX)
        for content in (b"\x00" * 31, b"\x00" * 33, b"zz" * 32):
            p = os.path.join(d, "bad.key")
            with open(p, "wb") as f:
                f.write(content)
            with self.assertRaises(pv.ProvError):
                pv.read_key_file(p)
        with self.assertRaises(pv.ProvError):                      # FR-42: never from inside the repository
            pv.read_key_file(os.path.join(pv.REPO, "README.md"))

    def test_factory_reset_needs_yes_and_reset_counter_is_hub_only(self):
        with self.assertRaises(pv.ProvError):
            pv.run(args(factory_reset=True), FakeBoard("node"), Quiet())
        b = FakeBoard("node")
        self.assertEqual(pv.run(args(factory_reset=True, yes=True), b, Quiet()), 0)
        self.assertIn("factory-reset CONFIRM", b.sent)
        with self.assertRaises(pv.ProvError):
            pv.run(args(reset_counter="3"), FakeBoard("node"), Quiet())
        h = FakeBoard("hub")
        self.assertEqual(pv.run(args(role="hub", reset_counter="all"), h, Quiet()), 0)
        self.assertEqual(h.sent, ["reset-counter all"])

    def test_raw_command_result(self):
        b = FakeBoard("node", refuse={"node"})
        self.assertEqual(pv.run(args(raw="prov node 0"), b, Quiet()), 3)

    def test_mask_and_plan(self):
        self.assertEqual(pv.mask("prov key 00ff"), "prov key <hidden>")
        self.assertEqual(pv.mask("prov pass abc def"), "prov pass <hidden>")
        self.assertEqual(pv.mask("prov vest 1"), "prov vest 1")
        with self.assertRaises(pv.ProvError):
            pv.plan_commands("node", {"margin": "3"})
        with self.assertRaises(pv.ProvError):
            pv.plan_commands("hub", {"grace": "3"})

    def test_log_refuses_an_existing_file(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "x.log")
        open(p, "w").close()
        with self.assertRaises(pv.ProvError):
            pv.Log(p)


if __name__ == "__main__":
    unittest.main()
