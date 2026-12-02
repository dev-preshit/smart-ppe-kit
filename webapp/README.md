# Smart PPE web app (S8 demo, NOT in the SRS)

Owner request 2026-11-30: a minimal management website built in parallel to the tested dashboard. It is **not** part
of SRS v1.2 and **not** tested to test-case level. The tested FR-60..63 dashboard (TC-60..63 PASS) is `dashboard/` and
stays the fallback.

Backend: Python, Django 5.2 + Django REST Framework, SQLite. Frontend: React 18 (Vite build), fonts bundled (no internet needed).

## Run it (bench PC)

```
cd webapp
py -m pip install -r requirements.txt            # once
cd frontend && npm install && npm run build      # once, and after any frontend change
cd ..
py manage.py migrate                             # once, and after a model change
py manage.py seed_demo                           # once: demo users, 3 vests, 6 workers (passwords in demo_users.txt, see below)
py manage.py runserver 127.0.0.1:8000            # the website: http://127.0.0.1:8000/
py manage.py simulate                            # second window: 3 demo hubs post messages (demo data only)
```

Runtime data (database, secret key, demo passwords `demo_users.txt`, demo hub tokens) lives outside the repo in
`%LOCALAPPDATA%\SmartPPE\webapp` (override with `PPE_VAR`), so it can never be committed and the secret scan of the
repo folder stays clean (DECISIONS 2026-11-30 S8 report 1 Q2 A).

Real hubs: run `py manage.py runserver 0.0.0.0:8000` with `PPE_HOSTS=<this PC's LAN IP>`, register the vest on the
Admin page (the token is shown once), and provision the hub over serial (`tools/provision.py`) with gw = this PC, port
8000 and that token. The hub posts to `/uplink` exactly as it does to `tools/gateway_stub.py`. `runserver` is Django's
development server: fine for the bench and the presentation, not for a production site.

## Roles

| Role | Sees | Can change |
|---|---|---|
| Administrator | everything | vests (register, token, status), users, points rules, plus everything a manager can |
| Site manager | everything except Admin | assign / give back kits, acknowledge alerts, add workers, confirm or waive penalties |
| Inspector (authority) | site now, vests, all items, workers and points, reports | nothing (read only) |

Workers have no login.

## Rules

- Live state, alerts and event time follow the dashboard rules (`dashboard/README.md`), per vest. De-duplication on
  (epoch, hub_seq) per vest; each vest has its own token.
- Compliance mistake: while a vest is assigned, at least one item is NOT_WORN (without the sensor-fault flag) for longer
  than the limit (Admin, default 60 s; demo seed 30 s). Offline items, sensor faults and hub faults are equipment
  faults and never count against the worker.
- Mistakes 1..3 in a calendar month (PC local time) are warnings (0 points). Every later one is a penalty
  (default 10 points) that stays *pending* until a manager confirms or waives it (waiving needs a reason; a waived
  mistake no longer counts). A shift of at least the minimum length (default 60 min) with no counted mistake earns
  reward points (default 5).
- Reports: per worker (shifts, hours, compliance % = assigned time without counted mistakes, warnings, penalties,
  rewards, points) and per vest (messages, alerts, equipment faults), CSV download or print.

## Tests

`py manage.py test core` (backend: ingest contract, de-duplication, alerts, mistakes, warnings -> penalty, waive,
reward, roles). The frontend has no automated tests.
