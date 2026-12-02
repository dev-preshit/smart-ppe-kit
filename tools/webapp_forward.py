"""tools/webapp_forward.py - demo helper (owner request 2026-12-03, A-178): follow the gateway stub's JSONL and re-post every stored hub message to the
web app's /uplink with the vest 1 demo token, so dashboard/ and the web app see the same messages.
The token is read from %LOCALAPPDATA%/SmartPPE/webapp/demo_tokens.json and never printed.
Usage: py tools/webapp_forward.py <stub.jsonl> [http://127.0.0.1:8000/uplink]
Start it after tools/gateway_stub.py and the web app (docs/s9_presentation_runbook.md 2b). Not part of the tested system."""
import json
import os
import sys
import time
import urllib.request

src = sys.argv[1]
url = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000/uplink"
tok = json.load(open(os.path.join(os.environ["LOCALAPPDATA"], "SmartPPE", "webapp", "demo_tokens.json"), encoding="utf-8"))["1"]
while not os.path.exists(src):
    time.sleep(0.2)
f = open(src, encoding="utf-8")
buf = ""
n_ok = n_fail = 0
while True:
    chunk = f.readline()
    if not chunk:
        time.sleep(0.05)
        continue
    buf += chunk
    if not buf.endswith("\n"):
        continue
    line, buf = buf.strip(), ""
    if not line:
        continue
    try:
        rec = json.loads(line)
    except ValueError:
        continue
    if not rec.get("stored"):
        continue
    body = json.dumps(rec["msg"]).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-PPE-Token": tok})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        code = "ERR %s" % type(e).__name__
    ms = int((time.time() - t0) * 1000)
    if code == 200:
        n_ok += 1
    else:
        n_fail += 1
    print("%s fwd %s seq=%s -> %s (%d ms) ok=%d fail=%d" % (time.strftime("%H:%M:%S"), rec["msg"].get("msg_type"),
          rec["msg"].get("hub_seq"), code, ms, n_ok, n_fail), flush=True)
