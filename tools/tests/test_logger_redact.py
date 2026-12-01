"""logger.redact: logs write <ssid>, never the Wi-Fi network name (DECISIONS 2026-11-30)."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import logger  # noqa: E402


class Redact(unittest.TestCase):
    def test_uplink_line(self):
        self.assertEqual(logger.redact("UPLINK start wifi=on ssid=HomeNet_5 gw=192.168.1.2:8080 token=set"),
                         "UPLINK start wifi=on ssid=<ssid> gw=192.168.1.2:8080 token=set")

    def test_prov_lines(self):
        self.assertEqual(logger.redact("PROV role=hub ssid=abc pass=set"), "PROV role=hub ssid=<ssid> pass=set")
        self.assertEqual(logger.redact("OK prov ssid=abc"), "OK prov ssid=<ssid>")

    def test_not_set_kept(self):
        s = "UPLINK start wifi=DISABLED(no ssid or gateway) ssid=(not set) gw=0.0.0.0:0"
        self.assertEqual(logger.redact(s), s)

    def test_other_lines_unchanged(self):
        s = "MSG msg_type=PACKET vest_id=1 node_id=3 hub_seq=7"
        self.assertEqual(logger.redact(s), s)


if __name__ == "__main__":
    unittest.main()
