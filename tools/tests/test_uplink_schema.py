"""TC-51 step 1 (host): every JSON object the hub serializer wrote in the host tests (test/host/build/uplink_samples.jsonl,
made by `make test`) validates against tools/schema/uplink.schema.json, and every msg_type of spec 10 is among them.
Needs the jsonschema package and a `make test` run first."""
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(HERE, "..", "..", "test", "host", "build", "uplink_samples.jsonl")
TYPES = {"PACKET", "NODE_OFFLINE", "NODE_REBOOT", "COMPLIANCE", "COUNTER_ANOMALY", "COUNTER_RESET", "HUB_BOOT", "HUB_FAULT", "HUB_STATUS"}


class UplinkSamples(unittest.TestCase):
    def test_every_sample_validates(self):
        from jsonschema import Draft202012Validator          # an ImportError here is a test error, not a skip
        with open(os.path.join(HERE, "..", "schema", "uplink.schema.json"), encoding="utf-8") as f:
            v = Draft202012Validator(json.load(f))
        self.assertTrue(os.path.exists(SAMPLES), "run make test in test/host first")
        with open(SAMPLES, encoding="utf-8") as f:
            objs = [json.loads(l) for l in f if l.strip()]
        self.assertGreaterEqual(len(objs), len(TYPES))
        for o in objs:
            errs = list(v.iter_errors(o))
            self.assertEqual(errs, [], "%s: %s" % (o.get("msg_type"), [e.message for e in errs[:3]]))
        self.assertEqual({o["msg_type"] for o in objs}, TYPES)


if __name__ == "__main__":
    unittest.main()
