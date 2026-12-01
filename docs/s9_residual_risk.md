# Residual-risk list (S9, for the presentation 2026-12-03)

DRAFT 1, 2026-12-01, S9 session, on feature/s9-integration at develop e0ed4d0 (S7 merged; S8 not merged yet).
Sources: DECISIONS.md (authority), test_logs/summary*.csv, docs/CHANGES.md, docs/bugs/BUGLOG.md.
Rows marked PENDING change when the S9 runs are done. Numbers are measured unless they say "estimate".

## 1. Tests not run or BLOCKED (no PASS)

| TC | Status | Why | Evidence instead | Source |
|---|---|---|---|---|
| TC-77 24 h soak | BLOCKED (S9 row to write): "deferred by owner, deadline, not run" | Deadline | S7 4 h run PASS at 43e7338 (1 h warm-up + 4 h: 0 resets, heap low-water 79800 flat, 1831 uploads none missing) | DECISIONS 2026-11-30 cut list |
| TC-13-real battery ADC read | BLOCKED | No resistor divider (only 270 / 220 ohm) | TC-13 PASS by injected battery value + host table | A-26, DECISIONS 2026-11-17 |
| TC-17 hub half (node fault -> hub OFFLINE + alert) | BLOCKED (S5 3ef6dad) | Deferred in the ease plan | Node half TC-17 PASS (S4 6cf5bdc); OFFLINE + alert path PASS in TC-27/TC-31 | A-38 |
| TC-70 alert latency | PENDING | Needs Preshit at the bench | - | S9 |
| TC-80 battery (informational) | PENDING | Hub meter reading by S7 still to do | S4 node readings (section 4) | S9 |
| TC-60..63 dashboard | PENDING merge | S8 PR not merged yet | PASS on feature/s8-dashboard 3bab593 | DECISIONS S8 report 1 |
| R3 release regression | REDUCED | "All 56 TCs on one tagged commit" not possible by the deadline | Every TC PASS on its own sprint commit; S9 final checks on develop (host, tools, traceability, scans) | test plan 5.5 |

## 2. Reduced counts (deadline, fast-track 2026-11-30)

| TC | Test plan | Run | Source |
|---|---|---|---|
| TC-71 reception | 100 events per node x 5 nodes | 100 events on 1 node (S9, PENDING); smoke 100/100 in S7 | cut list |
| TC-70 alert latency | 30 remove trials per node type (90) | 5 per type (15), by hand | cut list |
| TC-20 continuous scan | 1 h | 30 min (180 beacons) | A-96 |
| TC-53b Wi-Fi failing | 1 h | 30 min (180 beacons) | A-96 |
| TC-52 / TC-52b buffered retry | re-run on the final hub firmware | not re-run; older PASS stands (buffer logic unchanged) | cut list |
| TC-77 soak | 24 h | 4 h (+1 h warm-up) | cut list |

## 3. Owner deviations (PASS accepted by Preshit against the written rule)

| TC | What the rule says | What was measured / done | Source |
|---|---|---|---|
| TC-14 deep sleep | sleep flat below 1 mA | 0.6-1.6 mA on the dev board (power LED + regulator likely, not measured); PASS on try 5 of 5 | A-120, DECISIONS 2026-11-29 |
| TC-20 scan | every beacon >= 99 % (FR-20) | judged per event (A-100); events 180/180, single packets 93.33 % (owner limit 94 % not met, accepted) | DECISIONS S7 report 3 + 4 |
| TC-53b Wi-Fi failing | >= 99 % | events 177/180 = 98.33 % (all 3 lost inside Wi-Fi association attempts), accepted | A-101 |
| TC-52 outage | PC on Ethernet | PC on router Wi-Fi + phone USB tether; AP really off 30 min | A-92 |
| TC-77 start value | heap at the start | taken after a 1 h warm-up (owner reading of NFR-08) | S7 report 2 Q6 A |
| TC-01 identity | 5 boards | one identity after another on one board | A-24 |
| Test equipment (all sprints) | logic analyzer, sniffer, power switch, supply/profiler | edge recorder C3, observer C3, hand unplugs / USB reset line, injected battery value, multimeter in series | DECISIONS 2026-11-11 (D8, P2) |
| Motor pattern period | spec period | 2.3 s period kept, low time after the third ON 1800 +/- 100 ms | DECISIONS 2026-11-11 D5 |
| TC-45 step 3 | over the air | through the hub inject hook | A-89 |
| COM4 flash | node_build port list | flashed outside the list for physical node checks | DECISIONS S7 report 5 |

## 4. Open or deferred bugs

| Bug | Sev | Status | Risk | Source |
|---|---|---|---|---|
| BUG-009 node restarts on battery at a wake | P2 (P1 if seen on the product supply) | Deferred; S9 re-check "on the product battery supply" | Silent restart, counter block skips; the hub OFFLINE + alert after 785 s catches a node that stays silent. No product board exists: the S9 re-check can only repeat the dev board | DECISIONS 2026-11-29 |
| BUG-010 single packets lost with Wi-Fi active | P2 | Deferred | 3-6 % of single packets lost (93.33-97.22 % measured); events (5 copies) 280/280 with Wi-Fi connected | DECISIONS S7 report 3, 5 |
| BUG-007 motor ON across a crash | P1 | Fixed (task watchdog only) | A crash other than the task watchdog leaves the motor pin at its level until the reset: up to about 0.8 s ON once (manager estimate, not measured) | DECISIONS S5 report 2 Q1 |
| BUG-008 motor HIGH across a scan-stall restart | P1 | BUGLOG says "Fixed, retest pending"; the retest (TC-74 1 h) PASSED at 5abeae2 | Paperwork: BUGLOG not closed (S9 reports, does not edit S5's record) | summary_s5.csv |

## 5. Other residual risks (no bug record)

1. Events can be lost while the hub keeps failing to join Wi-Fi: 3 of 180 in 30 min; a lost NOT_WORN may be caught only at the next heartbeat (up to 6 min, manager inference, not measured). (S7 report 5)
2. Motor pin has no pull-down resistor during reset; "low at boot" is shown by the edge recorder only. (DECISIONS 2026-11-23)
3. Stuck awake and silent node after a wake, seen only with the meter in the supply path. (S4 report 10 Q3)
4. Observer sees the first copy after a wake less often (37 of 2480 bursts); needs a real sniffer; the hub needs one copy. (S4 report 6)
5. Node counter above 2^31 after reset-counter is not persisted until the int32 wrap (hook-only reachable). (S6 report 2 P4)
6. FSR thresholds 1537 / 88: a removal reading above 88 holds WORN; FSR recovers slowly after release (NOT_WORN line 0.07 V). Final check TC-70 (PENDING). (A-05, S7 report 5)
7. Hardware: COM4 board GPIO1 broken solder joint; a loose 10k contact let GPIO0 float. (S7 report 5)
8. After a node NVS erase the node restarts at counter 0; a hub that remembers it drops its packets as replays until the hub registry is reset. (S4 report 7)
9. Web app (feature/s8-webapp): owner request, demo only, not in SRS v1.2, not tested to TC level, Django development server only; real-hub check PENDING (diagnostic). dashboard/ is the tested deliverable and the presentation fallback. (S8 report 1 Q2, report 3)
10. PC loopback stalls up to about 5 s (S8 P1, cause unknown); S9 checks it with the real hub's posts (PENDING).
11. Toolchain documents (build_check.py, check_env.py, ci.yml, TOOLCHAIN, READMEs) still say esp32 core 3.0.7; the standard is 3.3.12; the pin-cleanup branch was never made. (DECISIONS base state, OPEN)
12. The real home Wi-Fi name is in logs pushed before 2026-11-30 (public repo, owner: "leave it"). (S7 report 2)
13. Missing tags s2-done, s3-done, s5-done (origin has s0-done, s0-docs-done, s1-done, s4-done, s4-done-2, s6-done, s7-done). Owner decides.
