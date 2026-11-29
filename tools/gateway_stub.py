#!/usr/bin/env python3
"""Gateway stub SC-05 (S7). TEST TOOL, not the real gateway.

POST /uplink  (the hub uplink, protocol spec 10):
  - token check: header X-PPE-Token must equal the token in --token-file (a file outside the repo; never printed).
    Without --token-file the token is not checked (logged as auth "unchecked").
  - arrival time on the PC clock; event time = arrival - age_ms (spec 10).
  - schema validation against tools/schema/uplink.schema.json (needs the jsonschema package; without it every record
    says schema "unchecked" and --require-schema refuses to start).
  - de-duplication on (boot epoch, hub_seq) (FR-50, spec 10.2). A HUB_BOOT starts a new epoch, except a retried
    HUB_BOOT: same detail, nothing after hub_seq 0 seen yet in the epoch, event time within DUP_BOOT_MS.
  - modes (start options or POST /_ctl from 127.0.0.1 with a JSON object):
      {"mode": "ok"|"fail"}      fail = answer 503 and store nothing (the uplink is "down")
      {"delay_ms": n}            wait n ms before answering (after storing)
      {"lose": n}                store the next n messages, then close the connection without an answer (lost response)
    GET /_ctl returns the current mode.
  - one JSON line per request in --log (JSONL): arrival, mono_ms, epoch, hub_seq, status, dup, stored, schema, auth, msg.
Any other path: answered 200 {"ok": true} and logged raw (the S3 recheck behaviour).

  py tools/gateway_stub.py --port 8080 --log test_logs/S7/TC-50_<sha7>.gw.jsonl --token-file C:\\keys\\gw_token.txt
  py tools/gateway_stub.py --summary test_logs/S7/TC-50_<sha7>.gw.jsonl      # per epoch: stored, gaps, duplicates, invalid
Windows may ask to allow Python through the firewall for private networks: allow it, the hub must reach this PC.
"""
import argparse
import datetime
import hmac
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

T0 = time.monotonic()
HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(HERE, "schema", "uplink.schema.json")
TOKEN_HEADER = "X-PPE-Token"
UPLINK_PATH = "/uplink"
DUP_BOOT_MS = 1500


def load_validator(path=SCHEMA_PATH):
    """A jsonschema validator, or None when the package is missing."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        return None
    with open(path, encoding="utf-8") as f:
        return Draft202012Validator(json.load(f))


class State:
    """Gateway memory: epochs, stored keys, mode. One lock for all of it (requests come on several threads)."""

    def __init__(self, token=None, validator=None, mode="ok", delay_ms=0, lose=0):
        self.lock = threading.Lock()
        self.token = token
        self.validator = validator
        self.mode, self.delay_ms, self.lose = mode, delay_ms, lose
        self.epoch = 0                # 0 = no HUB_BOOT seen yet
        self.seen = set()             # (epoch, hub_seq)
        self.epoch_max_seq = -1
        self.boot_detail = None
        self.boot_event_ms = None

    def ctl(self, d):
        with self.lock:
            if "mode" in d:
                if d["mode"] not in ("ok", "fail"):
                    raise ValueError("mode must be ok or fail")
                self.mode = d["mode"]
            if "delay_ms" in d:
                self.delay_ms = max(0, int(d["delay_ms"]))
            if "lose" in d:
                self.lose = max(0, int(d["lose"]))
            return self.snapshot()

    def snapshot(self):
        return {"mode": self.mode, "delay_ms": self.delay_ms, "lose": self.lose, "epoch": self.epoch}

    def accept(self, msg, event_ms):
        """Returns (epoch, dup). Caller holds the lock. msg is a dict with msg_type and hub_seq."""
        seq = msg.get("hub_seq")
        if msg.get("msg_type") == "HUB_BOOT" and seq == 0:
            retry = (self.epoch > 0 and self.epoch_max_seq == 0 and self.boot_detail == msg.get("detail")
                     and self.boot_event_ms is not None and abs(event_ms - self.boot_event_ms) <= DUP_BOOT_MS)
            if retry:
                return self.epoch, True
            self.epoch += 1
            self.epoch_max_seq = 0
            self.boot_detail = msg.get("detail")
            self.boot_event_ms = event_ms
            self.seen.add((self.epoch, 0))
            return self.epoch, False
        key = (self.epoch, seq)
        if key in self.seen:
            return self.epoch, True
        self.seen.add(key)
        if isinstance(seq, int) and seq > self.epoch_max_seq:
            self.epoch_max_seq = seq
        return self.epoch, False


class Handler(BaseHTTPRequestHandler):
    log_file = None
    state = State()
    protocol_version = "HTTP/1.0"

    def _write_log(self, rec):
        line = json.dumps(rec, sort_keys=False)
        print(line)
        sys.stdout.flush()
        if Handler.log_file:
            with open(Handler.log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _serve(self):
        body = self._body()
        path = self.path.split("?")[0]
        if path == "/_ctl":
            return self._ctl(body)
        if path == UPLINK_PATH and self.command == "POST":
            return self._uplink(body)
        rec = {"arrival": now_iso(), "mono_ms": mono_ms(), "method": self.command, "path": self.path,
               "from": self.client_address[0], "bytes": len(body), "body": body[:200].decode(errors="replace")}
        self._write_log(rec)
        self._reply(200, {"ok": True})

    def _ctl(self, body):
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return self._reply(403, {"error": "control from localhost only"})
        try:
            st = Handler.state.ctl(json.loads(body or b"{}")) if self.command == "POST" else Handler.state.snapshot()
        except (ValueError, TypeError) as e:
            return self._reply(400, {"error": str(e)})
        self._write_log({"arrival": now_iso(), "mono_ms": mono_ms(), "ctl": st})
        self._reply(200, st)

    def _uplink(self, body):
        st = Handler.state
        arrival_ms = mono_ms()
        rec = {"arrival": now_iso(), "mono_ms": arrival_ms, "from": self.client_address[0], "bytes": len(body)}
        given = self.headers.get(TOKEN_HEADER)
        if st.token is None:
            rec["auth"] = "unchecked"
        elif given is not None and hmac.compare_digest(given.encode(), st.token.encode()):
            rec["auth"] = "ok"
        else:
            rec["auth"] = "fail"
            rec["status"] = 401
            rec["stored"] = False
            self._write_log(rec)
            return self._reply(401, {"error": "token"})
        try:
            msg = json.loads(body)
            if not isinstance(msg, dict):
                raise ValueError("not an object")
        except ValueError as e:
            rec.update(status=400, stored=False, error="json: %s" % e, raw=body[:300].decode(errors="replace"))
            self._write_log(rec)
            return self._reply(400, {"error": "json"})
        rec["msg"] = msg
        rec["hub_seq"] = msg.get("hub_seq")
        if st.validator is None:
            rec["schema"] = "unchecked"
        else:
            errs = sorted(st.validator.iter_errors(msg), key=lambda e: list(e.path))
            rec["schema"] = "ok" if not errs else "invalid"
            if errs:
                rec["schema_errors"] = [e.message[:200] for e in errs[:5]]
        age = msg.get("age_ms") if isinstance(msg.get("age_ms"), int) else 0
        rec["event_mono_ms"] = arrival_ms - age
        with st.lock:
            if st.mode == "fail":
                rec.update(status=503, stored=False, epoch=st.epoch)
                lose = False
            else:
                epoch, dup = st.accept(msg, arrival_ms - age)
                rec.update(epoch=epoch, dup=dup, stored=not dup)
                lose = st.lose > 0 and not dup
                if lose:
                    st.lose -= 1
                rec["status"] = "lost" if lose else 200
            delay = st.delay_ms
        self._write_log(rec)
        if rec["status"] == 503:
            return self._reply(503, {"error": "uplink down (stub fail mode)"})
        if delay:
            time.sleep(delay / 1000.0)
        if lose:
            self.close_connection = True   # stored, but the hub gets no answer: it must retry (FR-50)
            return
        self._reply(200, {"ok": True})

    do_GET = do_POST = do_PUT = _serve

    def log_message(self, fmt, *args):   # the JSON line is the log; silence the default one
        pass


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def mono_ms():
    return int((time.monotonic() - T0) * 1000)


def make_server(host="0.0.0.0", port=8080, log=None, state=None):
    Handler.log_file = log
    Handler.state = state if state is not None else State()
    return ThreadingHTTPServer((host, port), Handler)


def summarize(path):
    """Per epoch: stored hub_seq list, gaps, duplicates, schema invalid, auth failures, out-of-order arrivals."""
    epochs = {}
    other = {"auth_fail": 0, "fail_503": 0, "lost": 0, "bad_json": 0, "schema_unchecked": 0}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if "msg" not in r and "auth" not in r:
                continue
            if r.get("auth") == "fail":
                other["auth_fail"] += 1
                continue
            if r.get("status") == 400:
                other["bad_json"] += 1
                continue
            if r.get("status") == 503:
                other["fail_503"] += 1
                continue
            if r.get("status") == "lost":
                other["lost"] += 1
            if r.get("schema") == "unchecked":
                other["schema_unchecked"] += 1
            e = epochs.setdefault(r.get("epoch"), {"stored": [], "dups": 0, "invalid": 0, "types": {}})
            if r.get("dup"):
                e["dups"] += 1
                continue
            e["stored"].append(r.get("hub_seq"))
            t = r["msg"].get("msg_type")
            e["types"][t] = e["types"].get(t, 0) + 1
            if r.get("schema") == "invalid":
                e["invalid"] += 1
    out = {"other": other, "epochs": {}}
    for ep, e in epochs.items():
        s = [x for x in e["stored"] if isinstance(x, int)]
        top = max(s) if s else -1
        have = set(s)
        out["epochs"][str(ep)] = {"stored": len(s), "first": min(s) if s else None, "last": top,
                                  "missing": [x for x in range(0, top + 1) if x not in have],
                                  "in_order": s == sorted(s), "dups_dropped": e["dups"], "schema_invalid": e["invalid"],
                                  "types": e["types"]}
    return out


def read_token(path):
    with open(path, encoding="utf-8") as f:
        tok = f.read().strip()
    if not tok:
        raise SystemExit("ERROR: the token file is empty")
    return tok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--log", help="append one JSON line per request to this file")
    ap.add_argument("--token-file", help="file holding the gateway token (outside the repo); never printed")
    ap.add_argument("--require-schema", action="store_true", help="refuse to start without the jsonschema package")
    ap.add_argument("--mode", choices=("ok", "fail"), default="ok")
    ap.add_argument("--delay-ms", type=int, default=0)
    ap.add_argument("--lose", type=int, default=0, help="lose the answer of the next N stored messages")
    ap.add_argument("--summary", metavar="JSONL", help="print the per-epoch summary of a stub log and exit")
    a = ap.parse_args(argv)
    if a.summary:
        print(json.dumps(summarize(a.summary), indent=1))
        return 0
    v = load_validator()
    if v is None and a.require_schema:
        print("ERROR: jsonschema is not installed (py -m pip install jsonschema); --require-schema given")
        return 2
    if a.log and os.path.exists(a.log):
        print("ERROR: %s exists; the stub never appends to an earlier run's log" % a.log)
        return 2
    st = State(token=read_token(a.token_file) if a.token_file else None, validator=v, mode=a.mode, delay_ms=a.delay_ms,
               lose=a.lose)
    srv = make_server(a.host, a.port, a.log, st)
    print("gateway_stub listening on %s:%d  token=%s schema=%s mode=%s" % (a.host, a.port, "checked" if st.token else "unchecked",
                                                                         "on" if v else "UNCHECKED (no jsonschema)", a.mode))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
