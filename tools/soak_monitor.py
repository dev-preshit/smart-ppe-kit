#!/usr/bin/env python3
"""SC-11 soak monitor (S7; TC-77 4 h preliminary run, S9 24 h). TEST TOOL. Offline analysis, no serial port.

Reads a hub serial capture (tools/logger.py format: '<ISO time> | <line>', '#' header lines) and optionally the gateway
stub JSONL of the same run, and reports:
  - hub resets: every 'BOOT reset_reason=<n>' line after the first start; planned ones are those preceded by a line
    the operator/driver marks with 'PLANNED RESET' (or a 'prov restart' / 'factory-reset' answer) within 30 s
  - node reboots: NODE_REBOOT messages per node (a BOOT=1 packet; planned node resets are listed by the caller)
  - free heap: the low-water mark of the first 'HEAP free=<n> min=<n>' line against the lowest one (drop in percent;
    the boot transient before the first line is not counted)
  - HUB_STATUS: count and the arrival intervals at the gateway (60 +/- 3 s, FR-54)
  - gateway: per-epoch missing hub_seq and schema-invalid counts (gateway_stub.summarize)
Verdict line (NFR-08): 0 unplanned hub resets, 0 unplanned node reboots, minimum free heap >= 99 % of the start value.

  py tools/soak_monitor.py --serial test_logs/S7/TC-77_<sha7>.log --gateway test_logs/S7/TC-77_<sha7>.gw.jsonl \
      [--planned-node-reboots 0] [--hours 4]
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gateway_stub  # noqa: E402

RE_LINE = re.compile(r"^(\S+) \| (.*)$")
RE_BOOT = re.compile(r"BOOT reset_reason=(\d+)")
RE_HEAP = re.compile(r"HEAP free=(\d+) min=(\d+)")
RE_PLANNED = re.compile(r"PLANNED RESET|OK prov restart|OK factory-reset|OK key stored|PPE_HOOK fault")
RE_NODE_REBOOT = re.compile(r"MSG msg_type=NODE_REBOOT vest_id=\d+ node_id=(\d)")
PLANNED_WINDOW_S = 30.0


def iso_s(t):
    """Seconds of the day-independent ISO time 'YYYY-MM-DDTHH:MM:SS.mmm' (enough for differences inside one run)."""
    import datetime
    return datetime.datetime.fromisoformat(t).timestamp()


def analyze_serial(path, warmup_h=0.0):
    boots, heaps, node_reboots, planned_marks = [], [], {}, []
    first_t = last_t = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for raw in f:
            raw = raw.rstrip("\r\n")
            if raw.startswith("#"):
                continue
            m = RE_LINE.match(raw)
            if not m:
                continue
            try:
                t = iso_s(m.group(1))
            except ValueError:
                continue
            line = m.group(2)
            first_t = t if first_t is None else first_t
            last_t = t
            if RE_PLANNED.search(line):
                planned_marks.append(t)
            b = RE_BOOT.search(line)
            if b:
                boots.append((t, int(b.group(1))))
            h = RE_HEAP.search(line)
            if h:
                heaps.append((t, int(h.group(1)), int(h.group(2))))
            n = RE_NODE_REBOOT.search(line)
            if n:
                node_reboots[int(n.group(1))] = node_reboots.get(int(n.group(1)), 0) + 1
    resets = []
    for i, (t, rr) in enumerate(boots):
        if i == 0:
            continue                                   # the start of the run
        planned = any(0 <= t - p <= PLANNED_WINDOW_S for p in planned_marks)
        resets.append({"t_s": round(t - first_t, 1) if first_t else None, "reset_reason": rr, "planned": planned})
    heap = None
    # DECISIONS 2026-11-30 Q6 A: the start value is the first HEAP line after the warm-up (0 = the first HEAP line)
    judged = [x for x in heaps if first_t is not None and x[0] - first_t >= warmup_h * 3600.0]
    if judged:  # NFR-08: the heap low-water mark (esp_get_minimum_free_heap_size) at the start value vs. the lowest one
        start = judged[0][2]
        mn = min(x[2] for x in judged)
        heap = {"start_min_free": start, "min_free": mn, "first_free": judged[0][1], "lowest_free": min(x[1] for x in judged),
                "last_free": judged[-1][1], "samples": len(judged), "drop_pct": round(100.0 * (start - mn) / start, 3),
                "warmup_h": warmup_h, "start_t_s": round(judged[0][0] - first_t, 1)}
        if warmup_h and heaps:
            heap["warmup_first_min_free"] = heaps[0][2]
    judged_h = ((last_t - judged[0][0]) / 3600.0) if judged else 0.0
    return {"duration_h": round((last_t - first_t) / 3600.0, 3) if first_t else 0, "judged_h": round(judged_h, 3), "hub_resets": resets,
            "node_reboots": node_reboots, "heap": heap}


def status_intervals(gw_path):
    """Arrival intervals (s) of consecutive stored HUB_STATUS within one epoch."""
    arr = []
    with open(gw_path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("stored") and r.get("msg", {}).get("msg_type") == "HUB_STATUS":
                arr.append((r.get("epoch"), r["mono_ms"], r["msg"].get("age_ms", 0)))
    iv = []
    for (e0, t0, a0), (e1, t1, a1) in zip(arr, arr[1:]):
        if e0 == e1:
            iv.append(round(((t1 - a1) - (t0 - a0)) / 1000.0, 3))    # generation interval: arrival minus age_ms
    return len(arr), iv


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serial", required=True)
    ap.add_argument("--gateway")
    ap.add_argument("--planned-node-reboots", type=int, default=0, help="node resets done on purpose during the run")
    ap.add_argument("--hours", type=float, help="required run length (TC-77: 4 in S7, 24 in S9), after the warm-up")
    ap.add_argument("--warmup-h", type=float, default=0.0, help="hours before the heap start value is taken (TC-77 S7: 1)")
    a = ap.parse_args(argv)
    rep = analyze_serial(a.serial, a.warmup_h)
    unplanned_hub = [r for r in rep["hub_resets"] if not r["planned"]]
    node_total = sum(rep["node_reboots"].values())
    ok = True
    reasons = []
    if unplanned_hub:
        ok = False; reasons.append("%d unplanned hub reset(s)" % len(unplanned_hub))
    if node_total > a.planned_node_reboots:
        ok = False; reasons.append("%d node reboot(s), %d planned" % (node_total, a.planned_node_reboots))
    if rep["heap"] is None:
        ok = False; reasons.append("no HEAP lines")
    elif rep["heap"]["min_free"] < 0.99 * rep["heap"]["start_min_free"]:
        ok = False; reasons.append("minimum free heap fell %.3f %% (> 1 %%)" % rep["heap"]["drop_pct"])
    if a.hours and rep["judged_h"] < a.hours - 0.02:          # the last HEAP line can be up to 60 s before the end
        ok = False; reasons.append("run %.2f h after the warm-up < %.2f h" % (rep["judged_h"], a.hours))
    if a.gateway:
        n, iv = status_intervals(a.gateway)
        rep["hub_status"] = {"count": n, "intervals_s_min": min(iv) if iv else None, "intervals_s_max": max(iv) if iv else None,
                             "outside_60pm3": sum(1 for x in iv if abs(x - 60) > 3)}
        rep["gateway"] = gateway_stub.summarize(a.gateway)
    print(json.dumps(rep, indent=1))
    print("VERDICT %s%s" % ("PASS" if ok else "FAIL", "" if ok else ": " + "; ".join(reasons)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
