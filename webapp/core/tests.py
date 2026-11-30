"""Backend tests of the S8 demo web app:  cd webapp && py manage.py test core"""
import datetime
import json

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.utils import timezone

from . import engine
from .models import Alert, Fault, Kit, Message, PointEntry, RuleSettings, Violation, Worker

TOK = "test-token-not-a-secret"


def boot(seq=0):
    return {"msg_type": "HUB_BOOT", "vest_id": 1, "hub_seq": seq, "age_ms": 0, "detail": {"reset_reason": "POWERON", "fw": "t"}}


def pkt(seq, n, state="WORN", batt=80, flags=0x60, age=0):
    return {"msg_type": "PACKET", "vest_id": 1, "hub_seq": seq, "age_ms": age, "node_id": n, "state": state,
            "pkt_type": "EVENT", "battery": batt, "flags": flags, "counter": 100 + seq}


class Base(TestCase):
    def setUp(self):
        self.kit = Kit.objects.create(vest_id=1, token_hash=engine.hash_token(TOK), token_hint=TOK[-4:])
        engine.ensure_nodes(self.kit)
        self.w = Worker.objects.create(employee_id="E1", name="Test Worker")
        self.t0 = timezone.now() - datetime.timedelta(hours=2)
        rs = RuleSettings.get()
        rs.violation_threshold_s, rs.reward_min_minutes, rs.warn_count, rs.penalty_points = 60, 30, 3, 10
        rs.save()

    def post(self, msg, at, tok=TOK):
        return engine.ingest(tok, json.dumps(msg), arrival=at)

    def kit_(self):
        return Kit.objects.get(pk=self.kit.pk)


class IngestTests(Base):
    def test_token_vest_schema_and_dedup(self):
        self.assertEqual(self.post(boot(), self.t0, tok="wrong")[0], 401)
        self.assertEqual(self.post(dict(boot(), vest_id=2), self.t0)[0], 403)
        self.assertEqual(self.post(boot(), self.t0), (200, {"ok": True}))
        self.assertEqual(self.post(boot(), self.t0 + datetime.timedelta(milliseconds=200))[1].get("dup"), True)   # retried boot
        self.assertEqual(self.post(pkt(1, 1), self.t0)[0], 200)
        self.assertEqual(self.post(pkt(1, 1), self.t0)[1].get("dup"), True)
        bad = dict(pkt(2, 1), state="MAYBE")
        self.assertEqual(self.post(bad, self.t0)[0], 200)                       # hub must not retry forever
        self.assertFalse(Message.objects.get(hub_seq=2).valid)
        self.assertEqual(self.kit_().nodes.get(node_id=1).state, "WORN")        # invalid message not applied
        self.post(boot(), self.t0 + datetime.timedelta(seconds=30))             # new epoch: hub_seq 1 again is new
        self.assertEqual(self.post(pkt(1, 1, "NOT_WORN"), self.t0 + datetime.timedelta(seconds=31))[1], {"ok": True})
        self.assertEqual(self.kit_().epoch, 2)

    def test_event_time_order_and_faults(self):
        self.post(boot(), self.t0)
        self.post(pkt(1, 2, age=120000), self.t0 + datetime.timedelta(seconds=200))
        m = Message.objects.get(hub_seq=1)
        self.assertEqual(m.event_time, self.t0 + datetime.timedelta(seconds=80))
        self.post(pkt(3, 3, "WORN"), self.t0 + datetime.timedelta(seconds=201))
        self.post(pkt(2, 3, "NOT_WORN"), self.t0 + datetime.timedelta(seconds=202))   # older hub_seq: no overwrite
        self.assertEqual(self.kit_().nodes.get(node_id=3).state, "WORN")
        self.post(pkt(4, 1, "NOT_WORN", flags=0x64), self.t0 + datetime.timedelta(seconds=203))
        self.assertTrue(Fault.objects.filter(kind="SENSOR_FAULT", node_id=1).exists())
        self.post({"msg_type": "HUB_FAULT", "vest_id": 1, "hub_seq": 5, "age_ms": 0, "detail": {"code": "GUARD"}},
                  self.t0 + datetime.timedelta(seconds=204))
        self.assertTrue(Fault.objects.filter(kind="HUB_FAULT:GUARD").exists())

    def test_alerts(self):
        self.post(boot(), self.t0)
        self.post(pkt(1, 3, "NOT_WORN"), self.t0)
        self.assertEqual(set(Alert.objects.filter(cleared__isnull=True).values_list("key", flat=True)), {"NOT_WORN:3"})
        self.post(pkt(2, 3, "WORN"), self.t0 + datetime.timedelta(seconds=1))
        self.assertFalse(Alert.objects.filter(cleared__isnull=True).exists())
        engine.tick(self.t0 + datetime.timedelta(seconds=182))                  # no HUB_STATUS ever: > 180 s after the last message
        self.assertEqual(list(Alert.objects.filter(cleared__isnull=True).values_list("key", flat=True)), ["HUB_SILENT"])


class PointsTests(Base):
    def mistake(self, t, seconds):
        """One removal of node 3 lasting `seconds` (messages at t and t+seconds)."""
        seq = self.kit_().epoch_max_seq + 1
        self.post(pkt(seq, 3, "NOT_WORN"), t)
        engine.tick(t + datetime.timedelta(seconds=seconds - 0.5))
        self.post(pkt(seq + 1, 3, "WORN"), t + datetime.timedelta(seconds=seconds))

    def test_short_removal_unassigned_and_offline_do_not_count(self):
        self.post(boot(), self.t0)
        self.mistake(self.t0 + datetime.timedelta(seconds=1), 200)                # kit not assigned
        engine.assign(self.kit_(), self.w, None, now=self.t0 + datetime.timedelta(seconds=300))
        self.mistake(self.t0 + datetime.timedelta(seconds=310), 30)               # shorter than 60 s
        self.post({"msg_type": "NODE_OFFLINE", "vest_id": 1, "hub_seq": 10, "age_ms": 0, "node_id": 4, "state": "OFFLINE",
                   "detail": {"last_seen_age_s": 780}}, self.t0 + datetime.timedelta(seconds=400))
        engine.tick(self.t0 + datetime.timedelta(seconds=600))
        self.assertEqual(Violation.objects.filter(counted=True).count(), 0)
        self.assertTrue(Fault.objects.filter(kind="OFFLINE").exists())

    def test_three_warnings_then_pending_penalty_waive_and_reward(self):
        self.post(boot(), self.t0)
        engine.assign(self.kit_(), self.w, None, now=self.t0)
        for i in range(5):
            self.mistake(self.t0 + datetime.timedelta(minutes=5 + 5 * i), 90)
        kinds = list(PointEntry.objects.order_by("created").values_list("kind", "status", "points"))
        self.assertEqual(kinds, [("warning", "auto", 0)] * 3 + [("penalty", "pending", -10)] * 2)
        self.assertEqual(engine.score(self.w), 0)                                # pending does not count yet
        p4, p5 = PointEntry.objects.filter(kind="penalty").order_by("created")
        engine.decide(p4, "confirm", None)
        engine.decide(p5, "waive", None, "sensor was loose")
        self.assertEqual(engine.score(self.w), -10)
        self.assertTrue(Violation.objects.get(pk=p5.violation_id).waived)
        with self.assertRaises(ValueError):
            engine.decide(p4, "waive", None)
        engine.give_back(self.kit_(), now=self.t0 + datetime.timedelta(minutes=40))
        self.assertFalse(PointEntry.objects.filter(kind="reward").exists())        # shift had counted mistakes
        engine.assign(self.kit_(), self.w, None, now=self.t0 + datetime.timedelta(minutes=41))
        engine.give_back(self.kit_(), now=self.t0 + datetime.timedelta(minutes=80))
        self.assertEqual(PointEntry.objects.get(kind="reward").points, 5)

    def test_open_removal_counts_on_tick_and_buffered_start(self):
        self.post(boot(), self.t0)
        engine.assign(self.kit_(), self.w, None, now=self.t0)
        t = self.t0 + datetime.timedelta(minutes=10)
        self.post(pkt(1, 2, "NOT_WORN", age=50000), t)                             # removal really happened 50 s earlier
        v = Violation.objects.get()
        self.assertEqual(v.start, t - datetime.timedelta(seconds=50))
        engine.tick(t + datetime.timedelta(seconds=11))
        self.assertTrue(Violation.objects.get().counted)
        self.assertEqual(PointEntry.objects.get().kind, "warning")


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        for r in ("admin", "manager", "authority"):
            User.objects.create_user(r, password="pw-%s-123" % r).groups.add(Group.objects.get_or_create(name=r)[0])

    def as_(self, role):
        self.client.logout()
        self.assertEqual(self.client.post("/api/login", {"username": role, "password": "pw-%s-123" % role},
                                          content_type="application/json").status_code, 200)

    def test_uplink_http_and_roles(self):
        r = self.client.post("/uplink", json.dumps(boot()), content_type="application/json", HTTP_X_PPE_TOKEN=TOK)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/overview").status_code, 403)       # not logged in
        self.as_("authority")
        self.assertEqual(self.client.get("/api/overview").json()["kits"][0]["vest_id"], 1)
        self.assertEqual(self.client.get("/api/report?export=csv").status_code, 200)
        for url, body in (("/api/assign", {"vest_id": 1, "worker_id": self.w.id}), ("/api/kits", {"vest_id": 9}),
                          ("/api/workers", {"employee_id": "X", "name": "Y"})):
            self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 403, url)
        self.as_("manager")
        self.assertEqual(self.client.post("/api/assign", {"vest_id": 1, "worker_id": self.w.id},
                                          content_type="application/json").status_code, 200)
        self.assertEqual(self.client.post("/api/kits", {"vest_id": 9}, content_type="application/json").status_code, 403)
        self.as_("admin")
        r = self.client.post("/api/kits", {"vest_id": 9, "label": "Vest 9"}, content_type="application/json").json()
        self.assertTrue(r["token"])
        self.assertEqual(Kit.objects.get(vest_id=9).token_hash, engine.hash_token(r["token"]))
        self.assertEqual(self.client.put("/api/settings", {"warn_count": 2}, content_type="application/json").json()["warn_count"], 2)
