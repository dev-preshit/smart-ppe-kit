# Dashboard (S8, SRS FR-60 to FR-63)

One local web page served by the gateway PC. Python standard library only (no npm, no packages).

```
py tools/gateway_stub.py --port 8080 --log run.gw.jsonl --token-file C:\keys\gw_token.txt   # the hub posts here
py dashboard/dashboard.py --gateway-log run.gw.jsonl                                         # http://127.0.0.1:8090/
```

- `dashboard.py` follows the gateway JSONL log (from the start, then every 0.2 s) and uses only messages the
  gateway stored (schema valid, duplicates already removed by the gateway on (epoch, hub_seq)).
- `index.html` polls `/api/state` every 1 s.
- Times are PC local time with milliseconds. Event time = gateway arrival - `age_ms` (FR-61).

What the page shows:

| Part | Content | Rule |
|---|---|---|
| Header | vest id, vest compliance | newest of COMPLIANCE, HUB_BOOT (NON_COMPLIANT), HUB_STATUS (all 5 WORN = COMPLIANT) |
| Nodes | state, battery %, low battery, last seen, link | from PACKET, HUB_STATUS, NODE_OFFLINE; low battery = LOW_BATT flag (bit 3); battery 255 = n/a; newer = higher (epoch, hub_seq); HUB_BOOT sets every node UNKNOWN |
| Alerts | NOT_WORN, OFFLINE, COUNTER_ANOMALY per node, HUB_SILENT | node alerts while the node is in that state; COUNTER_ANOMALY until COUNTER_RESET (node or all) or the node's next accepted PACKET; HUB_SILENT when no HUB_STATUS arrived for more than 180 s |
| History | event time, node, type, state, hub_seq, arrival | every stored message except HUB_STATUS, newest first by event time, up to 2000; COMPLIANCE COMPLIANT is shown as COMPLIANCE_RESTORED |

Tests: `tools/tests/test_dashboard.py` (model, server). Bench evidence TC-60..63: `tools/s8_bench.py` (gateway stub +
dashboard + headless Microsoft Edge in one process; the page reports its rendered DOM with `?report=1`).
