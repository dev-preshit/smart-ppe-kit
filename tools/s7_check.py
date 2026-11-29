#!/usr/bin/env python3
"""S7 uplink analyzer (TC-50, TC-51, TC-52, TC-54). TEST TOOL. Offline: a hub serial capture (tools/logger.py format)
and the gateway stub JSONL (tools/gateway_stub.py) of the same run. Prints the numbers and one VERDICT line.

  py tools/s7_check.py tc50 --serial hub.log --gateway gw.jsonl [--events 50]
      every hub MSG line (with hub_seq) appears exactly once at the gateway with the same fields, per boot; at least one
      lost response retried and stored once; with two or more boots: each boot is its own epoch starting at hub_seq 0.
  py tools/s7_check.py tc51 --gateway gw.jsonl
      every stored message validated "ok" against the schema; hub_seq gap-free per epoch (a loss-free run)
  py tools/s7_check.py tc52 --serial hub.log --gateway gw.jsonl --outage-start <hub t_ms> --outage-end <hub t_ms> [--events N]
      delivered in hub_seq order; missing hub_seq = the oldest messages of the outage (apart from superseded HUB_STATUS);
      missing count = dropped + superseded of the first HUB_STATUS generated after the restore; with N given: all N
      events delivered (N <= 100) or dropped = generated in the outage - superseded - 100; backoff 1 s doubling to 30 s
      in the hub UPL lines, HTTP time <= 2 s + 0.5 s margin per attempt
  py tools/s7_check.py uplink --serial hub.log --gateway gw.jsonl [--expect HUB_BOOT --expect HUB_FAULT:code=GUARD ...]
      S7 re-runs of older tests: the last boot arrives complete (each MSG stored once, same fields), each --expect stored
  py tools/s7_check.py tc54 --gateway gw.jsonl
      11 consecutive HUB_STATUS of one epoch: 10 arrival intervals 60 +/- 3 s; content fields present
"""
import argparse
import json
import re
import sys

RE_LINE = re.compile(r"^(?:(\S+) \| )?(.*)$")
RE_MSG = re.compile(r"MSG msg_type=(\w+) (.*) hub_seq=(\d+)\s*$")
RE_UPL = re.compile(r"UPL (ok|fail) seq=(\d+) type=(\w+) code=(-?\d+) took_ms=(\d+) fill=(\d+)(?: retry_in_ms=(\d+))? t_ms=(\d+)")
RESET_NAMES = ["UNKNOWN", "POWERON", "EXT", "SW", "PANIC", "INT_WDT", "TASK_WDT", "WDT", "DEEPSLEEP", "BROWNOUT", "SDIO", "USB",
               "JTAG", "EFUSE", "PWR_GLITCH", "CPU_LOCKUP"]
HUB_STATUS_FIELDS = ("uptime_s", "nodes", "diag", "buffer_fill", "dropped", "superseded")


def kv(text):
    return dict(re.findall(r"(\w+)=(\S+)", text))


def read_serial(path):
    """Boots as lists of hub messages {type, seq, f (fields), t_ms} and the UPL lines, in file order."""
    boots, upl = [], []
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.rstrip("\r\n")
            if raw.startswith("#"):
                continue
            line = RE_LINE.match(raw).group(2)
            m = RE_MSG.search(line)
            if m:
                f_ = kv(m.group(2))
                msg = {"type": m.group(1), "seq": int(m.group(3)), "f": f_, "t_ms": int(f_.get("t_ms", 0))}
                if msg["type"] == "HUB_BOOT" and msg["seq"] == 0:
                    boots.append([])
                if boots:
                    boots[-1].append(msg)
                continue
            u = RE_UPL.search(line)
            if u:
                upl.append({"ok": u.group(1) == "ok", "seq": int(u.group(2)), "type": u.group(3), "code": int(u.group(4)),
                            "took_ms": int(u.group(5)), "retry_in_ms": int(u.group(7)) if u.group(7) else None,
                            "t_ms": int(u.group(8)), "boot": len(boots)})
    return boots, upl


def read_pre_boot(path):
    """The hub MSG lines (with hub_seq) of a capture BEFORE its first HUB_BOOT hub_seq 0: the hub was already running."""
    pre = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.rstrip("\r\n")
            if raw.startswith("#"):
                continue
            m = RE_MSG.search(RE_LINE.match(raw).group(2))
            if not m:
                continue
            if m.group(1) == "HUB_BOOT" and int(m.group(3)) == 0:
                break
            f_ = kv(m.group(2))
            pre.append({"type": m.group(1), "seq": int(m.group(3)), "f": f_, "t_ms": int(f_.get("t_ms", 0))})
    return pre


def read_gateway(path):
    recs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                if "msg" in r or "auth" in r:
                    recs.append(r)
    return recs


def stored_by_epoch(recs):
    ep = {}
    for r in recs:
        if r.get("stored"):
            ep.setdefault(r["epoch"], []).append(r)
    return ep


def expected_json_fields(m):
    """The JSON fields a hub serial MSG line promises (spec 10.1 names; fw is not compared: serial and JSON differ)."""
    f, t = m["f"], m["type"]
    e = {"msg_type": t, "vest_id": int(f["vest_id"]), "hub_seq": m["seq"]}
    if "node_id" in f and t != "COUNTER_RESET":
        e["node_id"] = int(f["node_id"])
    if t in ("PACKET", "NODE_REBOOT", "NODE_OFFLINE", "COMPLIANCE"):
        e["state"] = f["state"]
    if t == "PACKET":
        e.update(pkt_type=f["pkt_type"], battery=int(f["battery"]), flags=int(f["flags"]), counter=int(f["counter"]))
    d = {}
    if t == "NODE_OFFLINE":
        d["last_seen_age_s"] = int(f["last_seen_age_s"])
    elif t == "NODE_REBOOT":
        d["missed"] = int(f["missed"])
    elif t == "COMPLIANCE":
        d["nodes_not_ok"] = [int(x) for x in f["nodes_not_ok"].strip("[]").split(",") if x]
    elif t == "COUNTER_ANOMALY":
        d.update(received_counter=int(f["received_counter"]), last_counter=int(f["last_counter"]))
    elif t == "COUNTER_RESET":
        d["scope"] = f["scope"]
        if f["scope"] == "node":
            d["node_id"] = int(f["node_id"])
    elif t == "HUB_BOOT":
        rr = int(f["reset_reason"])
        d["reset_reason"] = RESET_NAMES[rr] if rr < len(RESET_NAMES) else "OTHER"
    elif t == "HUB_FAULT":
        d["code"] = f["code"]
    return e, d


def compare(m, j):
    e, d = expected_json_fields(m)
    bad = [k for k, v in e.items() if j.get(k) != v]
    jd = j.get("detail", {})
    bad += ["detail." + k for k, v in d.items() if jd.get(k) != v]
    return bad


def cmd_tc50(a):
    boots, _ = read_serial(a.serial)
    recs = read_gateway(a.gateway)
    ep = stored_by_epoch(recs)
    epochs = sorted(ep)
    problems = []
    if len(boots) != len(epochs):
        problems.append("hub boots %d != gateway epochs %d" % (len(boots), len(epochs)))
    total, types = 0, {}
    for b, e in zip(boots, epochs):
        got = {}
        for r in ep[e]:
            got.setdefault(r["hub_seq"], []).append(r["msg"])
        for m in b:
            total += 1
            types[m["type"]] = types.get(m["type"], 0) + 1
            js = got.get(m["seq"], [])
            if len(js) != 1:
                problems.append("epoch %s hub_seq %d (%s) stored %d times" % (e, m["seq"], m["type"], len(js)))
                continue
            bad = compare(m, js[0])
            if bad:
                problems.append("epoch %s hub_seq %d (%s) fields differ: %s" % (e, m["seq"], m["type"], ",".join(bad)))
        extra = set(got) - {m["seq"] for m in b}
        if extra:
            problems.append("epoch %s: %d stored messages not in the hub log" % (e, len(extra)))
        if ep[e][0]["msg"].get("msg_type") != "HUB_BOOT" or ep[e][0]["hub_seq"] != 0:
            problems.append("epoch %s does not start with HUB_BOOT hub_seq 0" % e)
    lost = [(r["epoch"], r["hub_seq"]) for r in recs if r.get("status") == "lost"]
    retried = [k for k in lost if any(r.get("dup") and (r["epoch"], r["hub_seq"]) == k for r in recs)]
    if not lost:
        problems.append("no lost response in the run (step 3 not done)")
    elif len(retried) != len(lost):
        problems.append("lost responses %d, retried and de-duplicated %d" % (len(lost), len(retried)))
    if a.boots and len(boots) < a.boots:
        problems.append("hub boots %d < %d (step 4)" % (len(boots), a.boots))
    events = sum(v for k, v in types.items())
    if a.events and events < a.events:
        problems.append("hub messages %d < %d" % (events, a.events))
    print(json.dumps({"hub_messages": total, "types": types, "boots": len(boots), "epochs": epochs, "lost_responses": lost,
                      "lost_then_dedup": retried}, indent=1))
    for p in problems:
        print("PROBLEM", p)
    print("VERDICT %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


def cmd_tc51(a):
    recs = read_gateway(a.gateway)
    problems = []
    stored = [r for r in recs if r.get("stored")]
    sch = {}
    for r in stored:
        sch[r.get("schema")] = sch.get(r.get("schema"), 0) + 1
    if set(sch) != {"ok"}:
        problems.append("schema results %s (all must be ok)" % sch)
    gaps = {}
    for e, rs in stored_by_epoch(recs).items():
        seqs = sorted(r["hub_seq"] for r in rs)
        miss = [x for x in range(0, seqs[-1] + 1) if x not in set(seqs)]
        if miss:
            gaps[e] = miss
    if gaps and not a.allow_gaps:
        problems.append("hub_seq gaps %s" % gaps)
    print(json.dumps({"stored": len(stored), "schema": sch, "epochs": len(stored_by_epoch(recs)), "gaps": gaps}, indent=1))
    for p in problems:
        print("PROBLEM", p)
    print("VERDICT %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


def cmd_tc52(a):
    boots, upl = read_serial(a.serial)
    recs = read_gateway(a.gateway)
    if len(boots) != 1:
        print("PROBLEM the run must have exactly one hub boot (found %d)" % len(boots))
        print("VERDICT FAIL")
        return 1
    hub = boots[0]
    ep = stored_by_epoch(recs)
    stored = ep[sorted(ep)[0]] if ep else []
    problems = []
    seqs = [r["hub_seq"] for r in stored]
    if seqs != sorted(seqs):
        problems.append("delivered out of hub_seq order")
    have = set(seqs)
    by_seq = {m["seq"]: m for m in hub}
    outage = [m for m in hub if a.outage_start <= m["t_ms"] <= a.outage_end]
    missing = [m for m in hub if m["seq"] not in have]
    missing_nonstatus = [m["seq"] for m in missing if m["type"] != "HUB_STATUS"]
    delivered_outage_nonstatus = [m["seq"] for m in outage if m["seq"] in have and m["type"] != "HUB_STATUS"]
    if missing_nonstatus and delivered_outage_nonstatus and max(missing_nonstatus) > min(delivered_outage_nonstatus):
        problems.append("a missing message is newer than a delivered one (not the oldest)")
    # counts from the first HUB_STATUS generated after the restore (V12-08)
    after = [r for r in stored if r["msg"]["msg_type"] == "HUB_STATUS" and by_seq.get(r["hub_seq"], {}).get("t_ms", -1) > a.outage_end]
    counts = None
    if not after:
        problems.append("no HUB_STATUS generated after the restore was delivered")
    else:
        d = after[0]["msg"]["detail"]
        counts = {"hub_seq": after[0]["hub_seq"], "dropped": d["dropped"], "superseded": d["superseded"]}
        missing_before = [m for m in missing if m["seq"] < after[0]["hub_seq"]]
        if len(missing_before) != d["dropped"] + d["superseded"]:
            problems.append("missing hub_seq %d != dropped %d + superseded %d" % (len(missing_before), d["dropped"], d["superseded"]))
        gen_outage = len(outage)
        gen_status = sum(1 for m in outage if m["type"] == "HUB_STATUS")
        if a.events is not None:
            ev_delivered = sum(1 for m in outage if m["type"] == "PACKET" and m["seq"] in have)
            ev_total = sum(1 for m in outage if m["type"] == "PACKET")
            if ev_total != a.events:
                problems.append("hub log has %d PACKET in the outage, expected %d" % (ev_total, a.events))
            superseded_outage = gen_status - sum(1 for m in outage if m["type"] == "HUB_STATUS" and m["seq"] in have)
            want = max(0, gen_outage - superseded_outage - 100)
            if want == 0 and ev_delivered != ev_total:
                problems.append("%d of %d events delivered" % (ev_delivered, ev_total))
            if d["dropped"] != want:
                problems.append("dropped %d != generated %d - superseded %d - 100 = %d" % (d["dropped"], gen_outage, superseded_outage, want))
    # backoff and HTTP time from the UPL lines during the outage
    fails = [u for u in upl if not u["ok"] and a.outage_start <= u["t_ms"] <= a.outage_end + 60000]
    # a success between failures resets the backoff: check run by run
    runs, cur = [], []
    for u in upl:
        if u["ok"]:
            if cur:
                runs.append(cur); cur = []
        else:
            cur.append(u["retry_in_ms"])
    if cur:
        runs.append(cur)
    bad_runs = []
    for r in runs:
        w, want = 1000, []
        for _ in r:
            want.append(w); w = min(30000, w * 2)
        if r != want:
            bad_runs.append(r[:8])
    if bad_runs:
        problems.append("backoff sequences not 1 s doubling to 30 s: %s" % bad_runs[:3])
    slow = [u for u in upl if u["took_ms"] > 2500]
    if slow:
        problems.append("%d POST attempts took > 2.5 s (2 s timeout)" % len(slow))
    print(json.dumps({"hub_messages": len(hub), "generated_in_outage": len(outage), "delivered": len(stored),
                      "missing": [m["seq"] for m in missing], "counts_after_restore": counts, "failed_posts": len(fails),
                      "backoff_runs": [r[:8] for r in runs][:5], "max_took_ms": max([u["took_ms"] for u in upl] or [0])}, indent=1))
    for p in problems:
        print("PROBLEM", p)
    print("VERDICT %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


def cmd_tc54(a):
    recs = read_gateway(a.gateway)
    problems = []
    best = []
    for e, rs in stored_by_epoch(recs).items():
        st = [r for r in rs if r["msg"]["msg_type"] == "HUB_STATUS"]
        if len(st) > len(best):
            best = st
    best = best[:a.count]
    iv = [round((b["mono_ms"] - x["mono_ms"]) / 1000.0, 3) for x, b in zip(best, best[1:])]
    if len(best) < a.count:
        problems.append("only %d HUB_STATUS in one epoch (need %d)" % (len(best), a.count))
    out = [x for x in iv if abs(x - 60.0) > 3.0]
    if out:
        problems.append("intervals outside 60 +/- 3 s: %s" % out)
    seqs = [r["hub_seq"] for r in best]
    for r in best:
        d = r["msg"].get("detail", {})
        miss = [k for k in HUB_STATUS_FIELDS if k not in d]
        if miss or len(d.get("nodes", [])) != 5 or len(d.get("diag", {}).get("nodes", [])) != 5:
            problems.append("hub_seq %d content incomplete %s" % (r["hub_seq"], miss))
    ups = [r["msg"]["detail"].get("uptime_s") for r in best]
    if any(b <= x for x, b in zip(ups, ups[1:])):
        problems.append("uptime_s not increasing: %s" % ups)
    print(json.dumps({"hub_status": len(best), "hub_seq": seqs, "intervals_s": iv, "uptime_s": ups}, indent=1))
    for p in problems:
        print("PROBLEM", p)
    print("VERDICT %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


def expect_match(spec, rec):
    """spec 'TYPE' or 'TYPE:key=value' (key in the message or in its detail; values compared as text)."""
    t, _, kvs = spec.partition(":")
    m = rec.get("msg", {})
    if m.get("msg_type") != t:
        return False
    if kvs:
        k, _, v = kvs.partition("=")
        have = m.get(k, m.get("detail", {}).get(k))
        return str(have) == v
    return True


def cmd_uplink(a):
    """S7 re-runs of S3/S5/S6 tests with the gateway stub: the LAST hub boot of the capture arrives complete (every MSG
    line of that boot stored exactly once with the same fields, its epoch starting with HUB_BOOT hub_seq 0), and every
    --expect message is stored at least once in the run. Earlier boots may lose their unsent tail at the reset (RAM buffer)."""
    boots, _ = read_serial(a.serial)
    recs = read_gateway(a.gateway)
    ep = stored_by_epoch(recs)
    problems, summary = [], {"boots_in_log": len(boots), "epochs": sorted(ep), "stored": sum(len(v) for v in ep.values())}
    if not boots:
        # the hub was running before the capture and never restarted: nothing can be lost at a reset, so EVERY captured
        # message must be stored exactly once (one epoch); stored messages older than the capture are its backlog
        pre = read_pre_boot(a.serial)
        summary["mode"] = "no restart in the capture: all %d captured messages" % len(pre)
        if not pre:
            problems.append("no hub message in the capture")
        elif len(ep) != 1:
            problems.append("expected one gateway epoch for a capture without a restart, got %d" % len(ep))
        else:
            e = sorted(ep)[0]
            got = {}
            for r in ep[e]:
                got.setdefault(r["hub_seq"], []).append(r["msg"])
            for m in pre:
                js = got.get(m["seq"], [])
                if len(js) != 1:
                    problems.append("hub_seq %d (%s) stored %d times" % (m["seq"], m["type"], len(js)))
                    continue
                bad = compare(m, js[0])
                if bad:
                    problems.append("hub_seq %d (%s) fields differ: %s" % (m["seq"], m["type"], ",".join(bad)))
            first = min(m["seq"] for m in pre)
            extra = [s for s in got if s > first and s not in {m["seq"] for m in pre}]
            if extra:
                problems.append("%d stored messages newer than the capture start are not in the capture" % len(extra))
            summary["captured_messages"] = len(pre)
    elif not ep:
        problems.append("nothing stored at the gateway")
    else:
        last, e = boots[-1], max(ep)
        got = {}
        for r in ep[e]:
            got.setdefault(r["hub_seq"], []).append(r["msg"])
        if ep[e][0]["msg"].get("msg_type") != "HUB_BOOT" or ep[e][0]["hub_seq"] != 0:
            problems.append("the last epoch does not start with HUB_BOOT hub_seq 0")
        for m in last:
            js = got.get(m["seq"], [])
            if len(js) != 1:
                problems.append("last boot hub_seq %d (%s) stored %d times" % (m["seq"], m["type"], len(js)))
                continue
            bad = compare(m, js[0])
            if bad:
                problems.append("last boot hub_seq %d (%s) fields differ: %s" % (m["seq"], m["type"], ",".join(bad)))
        extra = set(got) - {m["seq"] for m in last}
        if extra:
            problems.append("%d stored messages of the last epoch are not in the capture" % len(extra))
        summary["last_boot_messages"] = len(last)
    stored = [r for r in recs if r.get("stored")]
    exp = {}
    for spec in a.expect or []:
        exp[spec] = sum(1 for r in stored if expect_match(spec, r))
        if not exp[spec]:
            problems.append("expected message %s not stored at the gateway" % spec)
    summary["expected"] = exp
    summary["schema_not_ok"] = sum(1 for r in stored if r.get("schema") not in ("ok", None))
    if summary["schema_not_ok"]:
        problems.append("%d stored messages failed the schema" % summary["schema_not_ok"])
    print(json.dumps(summary, indent=1))
    for p in problems:
        print("PROBLEM", p)
    print("VERDICT %s" % ("PASS" if not problems else "FAIL"))
    return 0 if not problems else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tc50"); p.add_argument("--serial", required=True); p.add_argument("--gateway", required=True)
    p.add_argument("--events", type=int, default=50); p.add_argument("--boots", type=int, default=2); p.set_defaults(fn=cmd_tc50)
    p = sub.add_parser("tc51"); p.add_argument("--gateway", required=True); p.add_argument("--allow-gaps", action="store_true")
    p.set_defaults(fn=cmd_tc51)
    p = sub.add_parser("tc52"); p.add_argument("--serial", required=True); p.add_argument("--gateway", required=True)
    p.add_argument("--outage-start", type=int, required=True); p.add_argument("--outage-end", type=int, required=True)
    p.add_argument("--events", type=int); p.set_defaults(fn=cmd_tc52)
    p = sub.add_parser("tc54"); p.add_argument("--gateway", required=True); p.add_argument("--count", type=int, default=11)
    p.set_defaults(fn=cmd_tc54)
    p = sub.add_parser("uplink"); p.add_argument("--serial", required=True); p.add_argument("--gateway", required=True)
    p.add_argument("--expect", action="append", help="TYPE or TYPE:key=value that must be stored (repeatable)")
    p.set_defaults(fn=cmd_uplink)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
