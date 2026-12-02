"""Tests for tools/s7_tc45b.py parsing (netsh, arp, nmap text) and s7_bench result. No network, no hub."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import s7_tc45b as t  # noqa: E402
import s7_bench as sb  # noqa: E402

ARP = """
Interface: 192.168.29.208 --- 0x7
  Internet Address      Physical Address      Type
  192.168.29.40         1c-db-d4-43-f6-cc     dynamic
"""
NETSH = """
SSID 1 : homenet
    Network type            : Infrastructure
    BSSID 1                 : aa:bb:cc:00:11:22
         Signal             : 90%
SSID 2 :
    BSSID 1                 : 1c:db:d4:43:f6:cd
"""
NMAP_TCP = """Nmap scan report for 192.168.29.40
Host is up, received user-set (0.0060s latency).
All 65535 scanned ports on 192.168.29.40 are in ignored states.
Not shown: 65535 closed tcp ports (conn-refused)

Nmap done: 1 IP address (1 host up) scanned in 40.12 seconds
"""
NMAP_UDP = """PORT     STATE         SERVICE REASON
68/udp   open|filtered dhcpc   no-response
5353/udp open          zeroconf udp-response
Nmap done: 1 IP address (1 host up) scanned in 9.1 seconds
"""


class Parse(unittest.TestCase):
    def test_arp(self):
        self.assertEqual(t.arp_mac(ARP, "192.168.29.40"), "1c:db:d4:43:f6:cc")
        self.assertIsNone(t.arp_mac(ARP, "192.168.29.4"))

    def test_bssids_and_ap_next_to_hub_mac(self):
        nets = t.bssids(NETSH)
        self.assertEqual(nets, [("homenet", "aa:bb:cc:00:11:22"), ("", "1c:db:d4:43:f6:cd")])
        bad = t.ap_problems("1c:db:d4:43:f6:cc", nets)
        self.assertEqual(len(bad), 1)
        self.assertIn("1c:db:d4:43:f6:cd", bad[0])
        self.assertEqual(t.ap_problems("1c:db:d4:43:f6:cc", nets[:1]), [])

    def test_hub_like_ssid(self):
        self.assertTrue(t.ap_problems("1c:db:d4:43:f6:cc", [("ESP_43F6CD", "02:00:00:00:00:01")]))

    def test_nmap_open_ports(self):
        self.assertEqual(t.open_ports(NMAP_TCP), ([], []))
        self.assertTrue(t.scanned_all(NMAP_TCP, 65535))
        hard, soft = t.open_ports(NMAP_UDP)
        self.assertEqual([h[0] for h in hard], ["5353/udp"])
        self.assertEqual([s[0] for s in soft], ["68/udp"])
        self.assertFalse(t.scanned_all("Nmap done: 1 IP address (0 hosts up)", 1))


def write_log(root, name, body):
    d = os.path.join(root, "test_logs", "S7")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    return os.path.join(d, name)


class Result(unittest.TestCase):
    HDR = "# tc=TC-76\n# sha=abc1234\n# mode=evidence\n# fw_check=ok hub=b495c3f8 common=f17ef75b\n"

    def args(self, **kw):
        a = mock.Mock(tc="TC-76", result="PASS", sha="abc1234", note=None)
        for k, v in kw.items():
            setattr(a, k, v)
        return a

    def run_result(self, root, a, ident=(0xb495c3f8, 0xf17ef75b, 0), head="abc1234"):
        import s5_build
        with mock.patch.object(sb.logger, "git_sha7", return_value=head), mock.patch.object(s5_build, "fw_identity", return_value=ident):
            return sb.cmd_result(a, root=root)

    def test_records_a_pass_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = write_log(d, "TC-76_abc1234.log", self.HDR + "2026 | VERDICT PASS 50 of 50\n")
            self.assertEqual(self.run_result(d, self.args()), 0)
            with open(os.path.join(d, "test_logs", "summary_s7.csv"), encoding="utf-8") as f:
                rows = f.read().splitlines()
            self.assertEqual(rows[0], "TC,sprint,date,sha,result")
            self.assertTrue(rows[1].startswith("TC-76,S7,") and rows[1].endswith(",abc1234,PASS"))
            self.assertIn("# RESULT,PASS,", open(p, encoding="utf-8").read())
            self.assertEqual(self.run_result(d, self.args()), 2)                  # second time refused

    def test_wrong_verdict_refused(self):
        with tempfile.TemporaryDirectory() as d:
            write_log(d, "TC-76_abc1234.log", self.HDR + "2026 | VERDICT FAIL 49 of 50\n")
            self.assertEqual(self.run_result(d, self.args()), 2)
            self.assertFalse(os.path.exists(os.path.join(d, "test_logs", "summary_s7.csv")))

    def test_rehearsal_refused(self):
        with tempfile.TemporaryDirectory() as d:
            write_log(d, "TC-76_abc1234.log", self.HDR.replace("evidence", "rehearsal (not evidence)") + "2026 | VERDICT PASS x\n")
            self.assertEqual(self.run_result(d, self.args()), 2)

    def test_older_run_needs_same_firmware(self):
        with tempfile.TemporaryDirectory() as d:
            write_log(d, "TC-76_abc1234.log", self.HDR + "2026 | VERDICT PASS x\n")
            self.assertEqual(self.run_result(d, self.args(), ident=(0xb495c3f9, 0xf17ef75b, 0), head="def5678"), 2)
            self.assertEqual(self.run_result(d, self.args(), head="def5678"), 0)

    def test_missing_log(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_result(d, self.args()), 2)


if __name__ == "__main__":
    unittest.main()
