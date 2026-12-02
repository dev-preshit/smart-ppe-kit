"""HTTP API of the S8 demo web app. Roles (Django groups): admin, manager, authority (read-only). No worker login.

Read endpoints: every role. Write endpoints: listed roles only. The hub endpoint /uplink uses the kit token, not a login.
"""
import csv
import datetime
import io
import secrets

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import Group, User
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import engine
from .models import (ROLES, Alert, Assignment, AuditLog, Fault, Kit, Message, NodeState, PointEntry, RuleSettings,
                     Violation, Worker)

ROLE_NAMES = ("admin", "manager", "authority")
HISTORY_LIMIT = 1000


def role_of(user):
    if not user or not user.is_authenticated or not user.is_active:
        return None
    if user.is_superuser:
        return "admin"
    for g in user.groups.all():
        if g.name in ROLE_NAMES:
            return g.name
    return None


def need(request, *roles):
    """None when allowed, else an error Response."""
    r = role_of(request.user)
    if r is None:
        return Response({"error": "no role"}, status=403)
    if roles and r not in roles:
        return Response({"error": "role %s may not do this" % r}, status=403)
    return None


def audit(request, action, detail=""):
    AuditLog.objects.create(user=request.user if request.user.is_authenticated else None, action=action, detail=detail[:300])


def iso(t):
    return None if t is None else t.isoformat(timespec="milliseconds")


# --- hub ---------------------------------------------------------------------------------------------------------
@csrf_exempt
def uplink(request):
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    code, reply = engine.ingest(request.headers.get("X-PPE-Token"), request.body)
    return JsonResponse(reply, status=code)


# --- auth --------------------------------------------------------------------------------------------------------
@api_view(["GET"])
@permission_classes([AllowAny])
@ensure_csrf_cookie
def me(request):
    if not request.user or not request.user.is_authenticated:
        return Response({"user": None})
    return Response({"user": request.user.username, "role": role_of(request.user)})


@api_view(["POST"])
@permission_classes([AllowAny])
def do_login(request):
    u = authenticate(request, username=request.data.get("username", ""), password=request.data.get("password", ""))
    if u is None or role_of(u) is None:
        AuditLog.objects.create(action="login_failed", detail=str(request.data.get("username", ""))[:60])
        return Response({"error": "wrong user name or password"}, status=400)
    login(request, u)
    audit(request, "login")
    return Response({"user": u.username, "role": role_of(u)})


@api_view(["POST"])
def do_logout(request):
    audit(request, "logout")
    logout(request)
    return Response({"ok": True})


# --- live views --------------------------------------------------------------------------------------------------
def node_json(nd):
    return {"node_id": nd.node_id, "role": ROLES[nd.node_id], "state": nd.state, "battery": nd.battery,
            "low_batt": nd.low_batt, "sensor_fault": nd.sensor_fault, "anomaly": nd.anomaly, "last_seen": iso(nd.last_seen)}


def alert_json(a):
    return {"id": a.id, "vest_id": a.kit.vest_id, "key": a.key, "raised": iso(a.raised), "cleared": iso(a.cleared),
            "ack_by": a.ack_by.username if a.ack_by else None, "ack_at": iso(a.ack_at), "ack_note": a.ack_note}


def kit_summary(kit, now):
    asg = kit.assignments.filter(end__isnull=True).select_related("worker").first()
    nodes = list(kit.nodes.all())
    alerts = list(kit.alerts.filter(cleared__isnull=True))
    silent = kit.last_message is None or any(a.key == "HUB_SILENT" for a in alerts)
    return {"vest_id": kit.vest_id, "label": kit.label, "site": kit.site, "status": kit.status, "compliance": kit.compliance,
            "worker": None if asg is None else {"id": asg.worker.id, "name": asg.worker.name, "employee_id": asg.worker.employee_id,
                                                "since": iso(asg.start)},
            "hub_online": not silent, "last_message": iso(kit.last_message), "last_status": iso(kit.last_status), "fw": kit.fw,
            "nodes": [node_json(n) for n in nodes], "alerts": [alert_json(a) for a in alerts],
            "low_batt": sum(1 for n in nodes if n.low_batt)}


@api_view(["GET"])
def overview(request):
    if (e := need(request)):
        return e
    now = timezone.now()
    kits = Kit.objects.exclude(status="retired").prefetch_related("nodes", "alerts")
    data = [kit_summary(k, now) for k in kits]
    return Response({"now": iso(now), "kits": data,
                     "totals": {"kits": len(data), "in_use": sum(k["status"] == "in_use" for k in data),
                                "non_compliant": sum(k["compliance"] != "COMPLIANT" and k["status"] == "in_use" for k in data),
                                "alerts": sum(len(k["alerts"]) for k in data),
                                "pending_penalties": PointEntry.objects.filter(status="pending").count()}})


def history_json(m):
    d = m.raw.get("detail") or {}
    typ = m.msg_type
    if typ == "PACKET":
        typ = m.raw.get("pkt_type") or "PACKET"
    elif typ == "COMPLIANCE" and m.state == "COMPLIANT":
        typ = "COMPLIANCE_RESTORED"
    return {"time": iso(m.event_time), "arrival": iso(m.arrival), "node": m.node_id if m.node_id is not None else d.get("node_id"),
            "type": typ, "state": m.state or d.get("code") or d.get("scope") or "", "hub_seq": m.hub_seq, "valid": m.valid}


@api_view(["GET"])
def kit_detail(request, vest_id):
    if (e := need(request)):
        return e
    kit = Kit.objects.filter(vest_id=vest_id).first()
    if kit is None:
        return Response({"error": "no such kit"}, status=404)
    now = timezone.now()
    d = kit_summary(kit, now)
    msgs = kit.messages.exclude(msg_type="HUB_STATUS").order_by("-event_time", "-id")[:HISTORY_LIMIT]
    d["history"] = [history_json(m) for m in msgs]
    ep = kit.violations.filter(end__isnull=True).first()
    d["open_mistake"] = None if ep is None else {"start": iso(ep.start), "nodes": ep.nodes, "counted": ep.counted}
    d["faults"] = [{"time": iso(f.time), "node": f.node_id, "kind": f.kind, "detail": f.detail} for f in kit.faults.all()[:50]]
    d["now"] = iso(now)
    return Response(d)


@api_view(["GET"])
def nodes(request):
    if (e := need(request)):
        return e
    rows = []
    for nd in NodeState.objects.select_related("kit").exclude(kit__status="retired"):
        r = node_json(nd)
        r.update(vest_id=nd.kit.vest_id, kit_label=nd.kit.label, site=nd.kit.site)
        rows.append(r)
    return Response({"nodes": rows, "now": iso(timezone.now())})


@api_view(["GET"])
def alerts(request):
    if (e := need(request)):
        return e
    q = Alert.objects.select_related("kit", "ack_by")
    if request.query_params.get("active") == "1":
        q = q.filter(cleared__isnull=True)
    return Response({"alerts": [alert_json(a) for a in q[:500]]})


@api_view(["POST"])
def alert_ack(request, alert_id):
    if (e := need(request, "admin", "manager")):
        return e
    a = Alert.objects.filter(pk=alert_id).first()
    if a is None:
        return Response({"error": "no such alert"}, status=404)
    a.ack_by, a.ack_at, a.ack_note = request.user, timezone.now(), str(request.data.get("note", ""))[:200]
    a.save()
    audit(request, "alert_ack", "%s vest %d: %s" % (a.key, a.kit.vest_id, a.ack_note))
    return Response(alert_json(a))


# --- kits ----------------------------------------------------------------------------------------------------------
def kit_row(k):
    asg = k.assignments.filter(end__isnull=True).select_related("worker").first()
    return {"vest_id": k.vest_id, "label": k.label, "site": k.site, "status": k.status, "token_hint": k.token_hint,
            "created": iso(k.created), "last_message": iso(k.last_message), "fw": k.fw,
            "worker": None if asg is None else asg.worker.name}


def new_token(kit):
    tok = secrets.token_urlsafe(24)
    kit.token_hash, kit.token_hint = engine.hash_token(tok), tok[-4:]
    return tok


@api_view(["GET", "POST"])
def kits(request):
    if request.method == "GET":
        if (e := need(request)):
            return e
        return Response({"kits": [kit_row(k) for k in Kit.objects.all()]})
    if (e := need(request, "admin")):
        return e
    try:
        vid = int(request.data.get("vest_id"))
        if not 1 <= vid <= 254:
            raise ValueError
    except (TypeError, ValueError):
        return Response({"error": "vest_id must be 1..254"}, status=400)
    if Kit.objects.filter(vest_id=vid).exists():
        return Response({"error": "vest %d is already registered" % vid}, status=400)
    k = Kit(vest_id=vid, label=str(request.data.get("label", ""))[:60], site=str(request.data.get("site", ""))[:60])
    tok = new_token(k)
    k.save()
    engine.ensure_nodes(k)
    audit(request, "kit_add", "vest %d" % vid)
    return Response({"kit": kit_row(k), "token": tok, "provision": provision_hint(k)})


def provision_hint(k):
    return ("Provision the hub over serial (tools/provision.py, role hub, vest %d) with gw = this PC's address and the "
            "token above; provision nodes 1..5 with vest %d. The token is shown only now." % (k.vest_id, k.vest_id))


@api_view(["PATCH"])
def kit_edit(request, vest_id):
    if (e := need(request, "admin")):
        return e
    k = Kit.objects.filter(vest_id=vest_id).first()
    if k is None:
        return Response({"error": "no such kit"}, status=404)
    st = request.data.get("status")
    if st is not None:
        if st not in dict(Kit.STATUS) or st == "in_use":
            return Response({"error": "status must be spare, maintenance or retired (in use = assign it)"}, status=400)
        if k.assignments.filter(end__isnull=True).exists():
            return Response({"error": "give the kit back first"}, status=400)
        k.status = st
    for f in ("label", "site"):
        if f in request.data:
            setattr(k, f, str(request.data[f])[:60])
    k.save()
    audit(request, "kit_edit", "vest %d %s" % (k.vest_id, dict(request.data)))
    return Response({"kit": kit_row(k)})


@api_view(["POST"])
def kit_token(request, vest_id):
    if (e := need(request, "admin")):
        return e
    k = Kit.objects.filter(vest_id=vest_id).first()
    if k is None:
        return Response({"error": "no such kit"}, status=404)
    tok = new_token(k)
    k.save()
    audit(request, "kit_token", "vest %d new token" % k.vest_id)
    return Response({"kit": kit_row(k), "token": tok, "provision": provision_hint(k)})


# --- workers, assignments ------------------------------------------------------------------------------------------
def worker_row(w, month_start):
    asg = w.assignments.filter(end__isnull=True).select_related("kit").first()
    month = w.violations.filter(counted=True, waived=False, start__gte=month_start).count()
    return {"id": w.id, "employee_id": w.employee_id, "name": w.name, "site": w.site, "active": w.active,
            "kit": None if asg is None else asg.kit.vest_id, "mistakes_this_month": month, "score": engine.score(w),
            "pending": w.points.filter(status="pending").count()}


@api_view(["GET", "POST"])
def workers(request):
    if request.method == "GET":
        if (e := need(request)):
            return e
        ms = engine.period_start(timezone.now())
        return Response({"workers": [worker_row(w, ms) for w in Worker.objects.all()],
                         "warn_count": RuleSettings.get().warn_count})
    if (e := need(request, "admin", "manager")):
        return e
    eid, name = str(request.data.get("employee_id", "")).strip(), str(request.data.get("name", "")).strip()
    if not eid or not name:
        return Response({"error": "employee id and name are needed"}, status=400)
    if Worker.objects.filter(employee_id=eid).exists():
        return Response({"error": "employee id %s exists" % eid}, status=400)
    w = Worker.objects.create(employee_id=eid[:30], name=name[:80], site=str(request.data.get("site", ""))[:60])
    audit(request, "worker_add", "%s %s" % (w.employee_id, w.name))
    return Response({"worker": worker_row(w, engine.period_start(timezone.now()))})


@api_view(["GET"])
def worker_detail(request, worker_id):
    if (e := need(request)):
        return e
    w = Worker.objects.filter(pk=worker_id).first()
    if w is None:
        return Response({"error": "no such worker"}, status=404)
    d = worker_row(w, engine.period_start(timezone.now()))
    d["points"] = [point_json(p) for p in w.points.all()[:200]]
    d["shifts"] = [{"vest_id": a.kit.vest_id, "start": iso(a.start), "end": iso(a.end)} for a in w.assignments.select_related("kit")[:100]]
    return Response(d)


@api_view(["PATCH"])
def worker_edit(request, worker_id):
    if (e := need(request, "admin", "manager")):
        return e
    w = Worker.objects.filter(pk=worker_id).first()
    if w is None:
        return Response({"error": "no such worker"}, status=404)
    for f in ("name", "site"):
        if f in request.data:
            setattr(w, f, str(request.data[f])[:80])
    if "active" in request.data:
        w.active = bool(request.data["active"])
    w.save()
    audit(request, "worker_edit", "%s %s" % (w.employee_id, dict(request.data)))
    return Response({"worker": worker_row(w, engine.period_start(timezone.now()))})


@api_view(["GET"])
def assignments(request):
    if (e := need(request)):
        return e
    q = Assignment.objects.select_related("kit", "worker", "by")
    if request.query_params.get("open") == "1":
        q = q.filter(end__isnull=True)
    return Response({"assignments": [{"id": a.id, "vest_id": a.kit.vest_id, "worker": a.worker.name, "worker_id": a.worker.id,
                                      "start": iso(a.start), "end": iso(a.end), "by": a.by.username if a.by else None}
                                     for a in q[:300]]})


@api_view(["POST"])
def do_assign(request):
    if (e := need(request, "admin", "manager")):
        return e
    k = Kit.objects.filter(vest_id=request.data.get("vest_id")).first()
    w = Worker.objects.filter(pk=request.data.get("worker_id"), active=True).first()
    if k is None or w is None:
        return Response({"error": "pick a kit and an active worker"}, status=400)
    try:
        engine.assign(k, w, request.user)
    except ValueError as ex:
        return Response({"error": str(ex)}, status=400)
    audit(request, "assign", "vest %d -> %s" % (k.vest_id, w.employee_id))
    return Response({"ok": True})


@api_view(["POST"])
def do_return(request):
    if (e := need(request, "admin", "manager")):
        return e
    k = Kit.objects.filter(vest_id=request.data.get("vest_id")).first()
    if k is None:
        return Response({"error": "no such kit"}, status=400)
    try:
        a = engine.give_back(k)
    except ValueError as ex:
        return Response({"error": str(ex)}, status=400)
    audit(request, "return", "vest %d from %s" % (k.vest_id, a.worker.employee_id))
    return Response({"ok": True})


# --- points ----------------------------------------------------------------------------------------------------------
def point_json(p):
    v = p.violation
    return {"id": p.id, "worker": p.worker.name, "worker_id": p.worker.id, "kind": p.kind, "points": p.points, "status": p.status,
            "reason": p.reason, "created": iso(p.created), "note": p.note,
            "decided_by": p.decided_by.username if p.decided_by else None, "decided_at": iso(p.decided_at),
            "violation": None if v is None else {"vest_id": v.kit.vest_id, "nodes": v.nodes, "start": iso(v.start),
                                                 "end": iso(v.end), "duration_s": v.duration_s}}


@api_view(["GET"])
def points(request):
    if (e := need(request)):
        return e
    q = PointEntry.objects.select_related("worker", "violation__kit", "decided_by")
    st = request.query_params.get("status")
    if st:
        q = q.filter(status=st)
    return Response({"points": [point_json(p) for p in q[:500]]})


@api_view(["POST"])
def point_decide(request, point_id):
    if (e := need(request, "admin", "manager")):
        return e
    p = PointEntry.objects.filter(pk=point_id).first()
    if p is None:
        return Response({"error": "no such entry"}, status=404)
    try:
        engine.decide(p, request.data.get("action"), request.user, str(request.data.get("note", "")))
    except ValueError as ex:
        return Response({"error": str(ex)}, status=400)
    audit(request, "points_" + p.status, "entry %d %s: %s" % (p.id, p.worker.employee_id, p.note))
    return Response(point_json(p))


# --- reports ---------------------------------------------------------------------------------------------------------
def report_data(start, end):
    """Per worker and per kit numbers for [start, end). Compliance % = assigned time without counted, not waived
    compliance mistakes / assigned time."""
    workers_out, kits_out = [], []
    for w in Worker.objects.all():
        assigned = mistakes_s = 0.0
        shifts = 0
        for a in w.assignments.filter(start__lt=end).filter(Q(end__isnull=True) | Q(end__gt=start)):
            s, e = max(a.start, start), min(a.end or timezone.now(), end)
            if e > s:
                assigned += (e - s).total_seconds()
                shifts += 1
        vq = w.violations.filter(counted=True, waived=False, start__gte=start, start__lt=end)
        for v in vq:
            mistakes_s += ((v.end or min(timezone.now(), end)) - v.start).total_seconds()
        pq = w.points.filter(created__gte=start, created__lt=end)
        workers_out.append({
            "employee_id": w.employee_id, "name": w.name, "site": w.site, "shifts": shifts, "hours": round(assigned / 3600, 2),
            "mistakes": vq.count(), "warnings": pq.filter(kind="warning").exclude(status="waived").count(),
            "penalties_confirmed": pq.filter(kind="penalty", status="confirmed").count(),
            "penalties_pending": pq.filter(kind="penalty", status="pending").count(),
            "waived": pq.filter(status="waived").count(), "rewards": pq.filter(kind="reward").count(),
            "points": sum(p.points for p in pq.filter(status__in=("auto", "confirmed"))),
            "compliance_pct": None if assigned == 0 else round(100 * max(0.0, assigned - mistakes_s) / assigned, 1)})
    for k in Kit.objects.all():
        fq = k.faults.filter(time__gte=start, time__lt=end)
        kinds = {}
        for f in fq:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        kits_out.append({"vest_id": k.vest_id, "label": k.label, "site": k.site, "status": k.status,
                         "messages": k.messages.filter(arrival__gte=start, arrival__lt=end).count(),
                         "alerts": k.alerts.filter(raised__gte=start, raised__lt=end).count(), "faults": kinds})
    return {"from": iso(start), "to": iso(end), "workers": workers_out, "kits": kits_out,
            "generated": iso(timezone.now())}


def report_range(request):
    loc = timezone.now().astimezone()
    d0 = parse_date(request.query_params.get("from") or "") or loc.date().replace(day=1)
    d1 = parse_date(request.query_params.get("to") or "") or loc.date()
    tz = loc.tzinfo
    start = datetime.datetime.combine(d0, datetime.time(), tzinfo=tz)
    end = datetime.datetime.combine(d1 + datetime.timedelta(days=1), datetime.time(), tzinfo=tz)
    return start, end


@api_view(["GET"])
def report(request):
    if (e := need(request)):
        return e
    start, end = report_range(request)
    data = report_data(start, end)
    audit(request, "report", "%s..%s" % (data["from"], data["to"]))
    if request.query_params.get("export") != "csv":
        return Response(data)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Smart PPE compliance report (demo web app)", data["from"], data["to"], "generated", data["generated"]])
    cols = ["employee_id", "name", "site", "shifts", "hours", "compliance_pct", "mistakes", "warnings", "penalties_confirmed",
            "penalties_pending", "waived", "rewards", "points"]
    w.writerow(cols)
    for r in data["workers"]:
        w.writerow([r[c] for c in cols])
    w.writerow([])
    w.writerow(["vest_id", "label", "site", "status", "messages", "alerts", "faults"])
    for k in data["kits"]:
        w.writerow([k["vest_id"], k["label"], k["site"], k["status"], k["messages"], k["alerts"],
                    "; ".join("%s=%d" % kv for kv in sorted(k["faults"].items()))])
    resp = HttpResponse(buf.getvalue(), content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="ppe_report_%s_%s.csv"' % (start.date(), (end - datetime.timedelta(days=1)).date())
    return resp


# --- admin: settings, users, audit ------------------------------------------------------------------------------------
SETTING_FIELDS = ("warn_count", "penalty_points", "reward_points", "violation_threshold_s", "reward_min_minutes")


@api_view(["GET", "PUT"])
def rule_settings(request):
    rs = RuleSettings.get()
    if request.method == "PUT":
        if (e := need(request, "admin")):
            return e
        for f in SETTING_FIELDS:
            if f in request.data:
                try:
                    v = int(request.data[f])
                    if v < 0 or (f == "warn_count" and v > 50) or v > 100000:
                        raise ValueError
                except (TypeError, ValueError):
                    return Response({"error": "%s must be a whole number in range" % f}, status=400)
                setattr(rs, f, v)
        rs.save()
        audit(request, "settings", str({f: getattr(rs, f) for f in SETTING_FIELDS}))
    elif (e := need(request)):
        return e
    return Response({f: getattr(rs, f) for f in SETTING_FIELDS} | {"hub_silent_s": settings.HUB_SILENT_S})


@api_view(["GET", "POST"])
def users(request):
    if (e := need(request, "admin")):
        return e
    if request.method == "POST":
        name, pw, role = str(request.data.get("username", "")).strip(), str(request.data.get("password", "")), request.data.get("role")
        if not name or role not in ROLE_NAMES:
            return Response({"error": "user name and a role (admin, manager, authority) are needed"}, status=400)
        if User.objects.filter(username=name).exists():
            return Response({"error": "user %s exists" % name}, status=400)
        from django.contrib.auth.password_validation import ValidationError, validate_password
        try:
            validate_password(pw)
        except ValidationError as ex:
            return Response({"error": " ".join(ex.messages)}, status=400)
        u = User.objects.create_user(name[:150], password=pw)
        u.groups.add(Group.objects.get_or_create(name=role)[0])
        audit(request, "user_add", "%s (%s)" % (name, role))
    rows = [{"id": u.id, "username": u.username, "role": role_of(u) if u.is_active else None, "active": u.is_active,
             "last_login": iso(u.last_login)} for u in User.objects.order_by("username")]
    return Response({"users": rows})


@api_view(["PATCH"])
def user_edit(request, user_id):
    if (e := need(request, "admin")):
        return e
    u = User.objects.filter(pk=user_id).first()
    if u is None:
        return Response({"error": "no such user"}, status=404)
    if u == request.user and request.data.get("active") is False:
        return Response({"error": "you cannot switch yourself off"}, status=400)
    if "active" in request.data:
        u.is_active = bool(request.data["active"])
        u.save(update_fields=["is_active"])
    audit(request, "user_edit", "%s %s" % (u.username, dict(request.data)))
    return Response({"ok": True})


@api_view(["GET"])
def audit_log(request):
    if (e := need(request, "admin")):
        return e
    return Response({"audit": [{"time": iso(a.time), "user": a.user.username if a.user else None, "action": a.action,
                                "detail": a.detail} for a in AuditLog.objects.select_related("user")[:300]]})


# --- frontend (built React app) -------------------------------------------------------------------------------------
ASSET_TYPES = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2", ".woff": "font/woff",
               ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}


def frontend(request, path=""):
    dist = settings.FRONTEND_DIST
    if path.startswith("assets/"):
        f = (dist / path).resolve()
        if dist.resolve() not in f.parents or not f.is_file():
            raise Http404()
        # explicit types: on Windows the registry may map .js to text/plain, and browsers refuse such a module script
        ctype = ASSET_TYPES.get(f.suffix.lower(), "application/octet-stream")
        return FileResponse(open(f, "rb"), content_type=ctype)
    index = dist / "index.html"
    if not index.is_file():
        return HttpResponse("Frontend not built: cd webapp/frontend && npm install && npm run build", status=503,
                            content_type="text/plain")
    return HttpResponse(index.read_bytes(), content_type="text/html; charset=utf-8")
