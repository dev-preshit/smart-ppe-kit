"""Uplink ingest, live state, alerts, compliance mistakes and points (S8 demo web app).

Ingest follows the hub contract (firmware/hub/src/hub_uplink.h, protocol spec 10): POST /uplink, header X-PPE-Token,
one JSON object; any 2xx = delivered, anything else is retried by the hub. So: wrong token -> 401, vest_id not the
kit's -> 403, duplicate -> 200 (not stored again), schema-invalid -> 200 stored with valid=False and not applied
(as tools/gateway_stub.py). De-duplication per kit on (epoch, hub_seq), the epoch increments on HUB_BOOT except a
retried HUB_BOOT (same rule as the stub). Event time = arrival - age_ms (FR-61).
"""
import datetime
import hashlib
import json
import threading

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Alert, Assignment, Fault, Kit, Message, NodeState, PointEntry, RuleSettings, Violation

LOCK = threading.Lock()            # one writer at a time inside this process (SQLite)
DUP_BOOT_MS = 1500
FLAG_SENSOR_FAULT = 0x04
_validator = None


def hash_token(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def validator():
    global _validator
    if _validator is None:
        from jsonschema import Draft202012Validator
        with open(settings.UPLINK_SCHEMA, encoding="utf-8") as f:
            _validator = Draft202012Validator(json.load(f))
    return _validator


def ensure_nodes(kit):
    for n in range(1, 6):
        NodeState.objects.get_or_create(kit=kit, node_id=n)


# --- ingest ------------------------------------------------------------------------------------------------------
def ingest(token, body, arrival=None):
    """Returns (http_status, reply dict)."""
    arrival = arrival or timezone.now()
    kit = Kit.objects.filter(token_hash=hash_token(token)).first() if token else None
    if kit is None:
        return 401, {"error": "token"}
    try:
        msg = json.loads(body)
        if not isinstance(msg, dict):
            raise ValueError("not an object")
    except ValueError:
        return 400, {"error": "json"}
    if msg.get("vest_id") != kit.vest_id:
        return 403, {"error": "vest_id %r is not this kit's (%d)" % (msg.get("vest_id"), kit.vest_id)}
    valid = validator().is_valid(msg)
    age = msg.get("age_ms") if isinstance(msg.get("age_ms"), int) else 0
    event = arrival - datetime.timedelta(milliseconds=age)
    seq = msg.get("hub_seq") if isinstance(msg.get("hub_seq"), int) else -1
    with LOCK, transaction.atomic():
        kit = Kit.objects.select_for_update().get(pk=kit.pk)
        epoch, dup = _accept(kit, msg, seq, event)
        if dup:
            kit.save()
            return 200, {"ok": True, "dup": True}
        m = Message.objects.create(kit=kit, epoch=epoch, hub_seq=seq, msg_type=str(msg.get("msg_type"))[:20],
                                   node_id=msg.get("node_id") if isinstance(msg.get("node_id"), int) else None,
                                   state=str(msg.get("state") or "")[:16], arrival=arrival, event_time=event,
                                   valid=valid, raw=msg)
        kit.last_message = arrival
        if valid:
            ensure_nodes(kit)
            _apply(kit, m, msg, epoch, seq, event, arrival)
        kit.save()
        evaluate(kit, arrival, at=min(event, arrival))
    return 200, {"ok": True}


def _accept(kit, msg, seq, event):
    if msg.get("msg_type") == "HUB_BOOT" and seq == 0:
        retry = (kit.epoch > 0 and kit.epoch_max_seq == 0 and kit.boot_detail == msg.get("detail")
                 and kit.boot_event is not None and abs((event - kit.boot_event).total_seconds() * 1000) <= DUP_BOOT_MS)
        if retry:
            return kit.epoch, True
        kit.epoch += 1
        kit.epoch_max_seq = 0
        kit.boot_detail = msg.get("detail")
        kit.boot_event = event
        return kit.epoch, False
    if Message.objects.filter(kit=kit, epoch=kit.epoch, hub_seq=seq).exists():
        return kit.epoch, True
    if seq > kit.epoch_max_seq:
        kit.epoch_max_seq = seq
    return kit.epoch, False


def _set_node(kit, n, order, **kw):
    """Update node n only if this message is newer (higher (epoch, hub_seq)) than its last update."""
    nd = NodeState.objects.filter(kit=kit, node_id=n).first()
    if nd is None or (nd.order_epoch, nd.order_seq) > order:
        return None
    old_flags = nd.flags
    for k, v in kw.items():
        setattr(nd, k, v)
    nd.order_epoch, nd.order_seq = order
    nd.save()
    if nd.sensor_fault and not ((old_flags or 0) & FLAG_SENSOR_FAULT):
        Fault.objects.create(kit=kit, node_id=n, kind="SENSOR_FAULT", time=kw.get("last_seen") or timezone.now(),
                             detail="SENSOR_FAULT flag set by the node")
    return nd


def _set_compliance(kit, state, order):
    if (kit.compliance_epoch, kit.compliance_seq) <= order:
        kit.compliance = state
        kit.compliance_epoch, kit.compliance_seq = order


def _apply(kit, m, msg, epoch, seq, event, arrival):
    t = msg["msg_type"]
    n = msg.get("node_id")
    order = (epoch, seq)
    d = msg.get("detail") or {}
    if t == "PACKET":
        _set_node(kit, n, order, state=msg["state"], battery=msg["battery"], flags=msg["flags"], last_seen=event, anomaly=False)
    elif t == "NODE_REBOOT":
        _set_node(kit, n, order, state=msg["state"])
    elif t == "NODE_OFFLINE":
        _set_node(kit, n, order, state="OFFLINE", last_seen=event - datetime.timedelta(seconds=d["last_seen_age_s"]))
        Fault.objects.create(kit=kit, node_id=n, kind="OFFLINE", time=event,
                             detail="no packet for %d s" % d["last_seen_age_s"])
    elif t == "HUB_STATUS":
        kit.last_status = arrival
        for e in d["nodes"]:
            _set_node(kit, e["node_id"], order, state=e["state"], battery=e["battery"], flags=e["flags"],
                      last_seen=event - datetime.timedelta(seconds=e["last_seen_age_s"]))
        _set_compliance(kit, "COMPLIANT" if all(e["state"] == "WORN" for e in d["nodes"]) else "NON_COMPLIANT", order)
    elif t == "HUB_BOOT":
        NodeState.objects.filter(kit=kit).update(state="UNKNOWN", order_epoch=epoch, order_seq=seq)
        _set_compliance(kit, "NON_COMPLIANT", order)
        kit.fw = str(d.get("fw", ""))[:80]
        kit.reset_reason = str(d.get("reset_reason", ""))[:40]
    elif t == "COMPLIANCE":
        _set_compliance(kit, msg["state"], order)
    elif t == "COUNTER_ANOMALY":
        NodeState.objects.filter(kit=kit, node_id=n).update(anomaly=True)
    elif t == "COUNTER_RESET":
        q = NodeState.objects.filter(kit=kit)
        if d.get("scope") != "all":
            q = q.filter(node_id=d.get("node_id"))
        q.update(anomaly=False)
    elif t == "HUB_FAULT":
        Fault.objects.create(kit=kit, kind="HUB_FAULT:%s" % d["code"], time=event, detail="hub reported %s" % d["code"])


# --- alerts and compliance mistakes --------------------------------------------------------------------------------
def wanted_alerts(kit, now):
    want = set()
    for nd in kit.nodes.all():
        if nd.state in ("NOT_WORN", "OFFLINE"):
            want.add("%s:%d" % (nd.state, nd.node_id))
        if nd.anomaly:
            want.add("COUNTER_ANOMALY:%d" % nd.node_id)
    if kit.status not in ("retired", "maintenance") and kit.last_message is not None:
        ref = kit.last_status or kit.last_message
        if (now - ref).total_seconds() > settings.HUB_SILENT_S:
            want.add("HUB_SILENT")
    return want


def evaluate(kit, now, at=None):
    """Alerts + the open compliance-mistake episode of one kit. Called on every message (at = its event time, so a
    buffered message opens or closes the episode when it really happened) and every tick (at = now)."""
    want = wanted_alerts(kit, now)
    for a in Alert.objects.filter(kit=kit, cleared__isnull=True):
        if a.key in want:
            want.discard(a.key)
        else:
            a.cleared = now
            a.save(update_fields=["cleared"])
    for k in want:
        Alert.objects.create(kit=kit, key=k, raised=now)
    _episode(kit, now, at or now)


def _episode(kit, now, at):
    asg = Assignment.objects.filter(kit=kit, end__isnull=True).first()
    ep = Violation.objects.filter(kit=kit, end__isnull=True).first()
    nw = sorted(nd.node_id for nd in kit.nodes.all() if nd.state == "NOT_WORN" and not nd.sensor_fault)
    if ep and (not nw or asg is None or ep.assignment_id != asg.id):
        close_episode(ep, max(at, ep.start))
        ep = None
    if asg and nw and ep is None:
        ep = Violation.objects.create(kit=kit, worker=asg.worker, assignment=asg, nodes=nw, start=max(at, asg.start))
    if ep:
        if set(nw) - set(ep.nodes):
            ep.nodes = sorted(set(ep.nodes) | set(nw))
            ep.save(update_fields=["nodes"])
        if not ep.counted and (now - ep.start).total_seconds() >= RuleSettings.get().violation_threshold_s:
            count_violation(ep, now)


def close_episode(ep, now):
    ep.end = now
    ep.save(update_fields=["end"])


def period_start(t):
    """Start of the calendar month of t in the PC's local time (warnings reset every month)."""
    loc = t.astimezone()
    return loc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def count_violation(ep, now):
    rs = RuleSettings.get()
    ep.counted = True
    ep.save(update_fields=["counted"])
    n = Violation.objects.filter(worker=ep.worker, counted=True, waived=False, start__gte=period_start(ep.start),
                                 start__lte=ep.start).count()
    if n <= rs.warn_count:
        PointEntry.objects.create(worker=ep.worker, kind="warning", points=0, status="auto", violation=ep, created=now,
                                  reason="Compliance mistake %d of %d this month: warning" % (n, rs.warn_count))
    else:
        PointEntry.objects.create(worker=ep.worker, kind="penalty", points=-rs.penalty_points, status="pending", violation=ep,
                                  created=now, reason="Compliance mistake %d this month (more than %d): penalty" % (n, rs.warn_count))


def decide(entry, action, user, note=""):
    """Manager decision on a warning or penalty. Waive = not the worker's fault: the mistake no longer counts."""
    if entry.kind == "reward" or entry.status in ("confirmed", "waived"):
        raise ValueError("entry already decided or not a warning/penalty")
    if action not in ("confirm", "waive"):
        raise ValueError("action must be confirm or waive")
    entry.status = "confirmed" if action == "confirm" else "waived"
    entry.decided_by, entry.decided_at, entry.note = user, timezone.now(), note[:200]
    entry.save()
    if action == "waive" and entry.violation_id:
        Violation.objects.filter(pk=entry.violation_id).update(waived=True)


def score(worker):
    return sum(p.points for p in worker.points.filter(status__in=("auto", "confirmed")))


# --- kits on shift ---------------------------------------------------------------------------------------------------
def assign(kit, worker, user, now=None):
    now = now or timezone.now()
    with LOCK, transaction.atomic():
        if kit.status in ("retired", "maintenance"):
            raise ValueError("kit %d is %s" % (kit.vest_id, kit.status))
        if Assignment.objects.filter(kit=kit, end__isnull=True).exists():
            raise ValueError("kit %d is already assigned" % kit.vest_id)
        if Assignment.objects.filter(worker=worker, end__isnull=True).exists():
            raise ValueError("%s already has a kit" % worker.name)
        a = Assignment.objects.create(kit=kit, worker=worker, start=now, by=user)
        kit.status = "in_use"
        kit.save(update_fields=["status"])
        evaluate(kit, now)
    return a


def give_back(kit, now=None):
    """End the shift: close the open episode; reward a fully compliant shift."""
    now = now or timezone.now()
    with LOCK, transaction.atomic():
        a = Assignment.objects.filter(kit=kit, end__isnull=True).first()
        if a is None:
            raise ValueError("kit %d is not assigned" % kit.vest_id)
        ep = Violation.objects.filter(kit=kit, end__isnull=True).first()
        if ep:
            if not ep.counted and (now - ep.start).total_seconds() >= RuleSettings.get().violation_threshold_s:
                count_violation(ep, now)
            close_episode(ep, now)
        a.end = now
        a.save(update_fields=["end"])
        kit.status = "spare"
        kit.save(update_fields=["status"])
        rs = RuleSettings.get()
        minutes = (a.end - a.start).total_seconds() / 60
        if minutes >= rs.reward_min_minutes and not a.violations.filter(counted=True, waived=False).exists():
            PointEntry.objects.create(worker=a.worker, kind="reward", points=rs.reward_points, status="auto", assignment=a,
                                      created=now, reason="Fully compliant shift (%.0f min)" % minutes)
    return a


# --- tick ------------------------------------------------------------------------------------------------------------
def tick(now=None):
    now = now or timezone.now()
    with LOCK, transaction.atomic():
        for kit in Kit.objects.exclude(status="retired"):
            evaluate(kit, now)


def start_ticker():
    """Background thread for the time-based rules (hub silence, mistake threshold). Started by the server process."""
    import time

    from django.db import close_old_connections

    def run():
        while True:
            try:
                tick()
            except Exception as e:        # keep the server alive; the next tick retries
                print("tick error: %r" % e)
            finally:
                close_old_connections()
            time.sleep(settings.TICK_S)
    threading.Thread(target=run, name="ppe-tick", daemon=True).start()
