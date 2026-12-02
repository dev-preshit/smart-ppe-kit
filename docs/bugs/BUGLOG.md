# Bug log (docs/bugs/BUGLOG.md)

| ID | Title | Sev | Status | Found in (TC, sprint) | Req | Fix commit | Regression test | Closed |
|---|---|---|---|---|---|---|---|---|
| BUG-001 | `tools/s1_run.py` reported TC-12 FAIL: tool-test discovery failed (start directory not importable) | P3 | Closed | TC-12, S1 (authoring dry run) | FR-12 (evidence tooling only) | 3b465b1 | `tools/s1_run.py` TC-12 now requires the tool tests to run and pass; discovery runs in CI | S1 |
| BUG-002 | `PpeNodeCounter::resume()` accepts an implausible RTC image (for example zeroed) and next() can then lower the persisted ceiling | P2 | Closed | none failed; found in S1 review (TC-75 scope) | FR-11, FR-17, NFR-06 | 3163744 | `test_counter.cpp`: `resume_refuses_implausible_rtc_image` (guard: `resume_accepts_every_image_the_counter_can_produce`) | S1 |
| BUG-003 | `PpeNodeCounter::next()` dereferences a null store when the block must be extended (counter built with a null store and then `resume()`d) | P3 | Closed | none failed; found in S1 review (TC-17 scope) | FR-17 | d6ae406 | `test_counter.cpp`: `next_with_null_store_refuses_instead_of_crashing` | S1 |
| BUG-004 | `ppe_hmac_tag()` writes through a null `tag` pointer | P3 | Closed | none failed; found in S1 review (TC-12 scope) | FR-12 | 80e23f2 | `test_proto.cpp`: `hmac_tag_null_output_returns_false` | S1 |
| BUG-005 | `ppe_rx_filter()` writes through a null `out` pointer | P3 | Closed | none failed; found in S1 review (TC-22 scope) | FR-22 | 2018c57 | `test_filter.cpp`: `filter_null_out_is_drop_len` | S1 |
| BUG-006 | S1 run 20261018-200608_5062d2d invalid: tools missing in the run environment | P3 | Not a bug | TC-12, TC-42, TC-78, TC-79, S1 | - | - | re-run 20261018-204717_10f6072 | 2026-10-18 |
| BUG-007 | Motor output stays ON about 540 ms when the task watchdog fires during an ON pulse (M-08 'output low before the restart' not implemented) | P1 | Fixed | TC-30b rehearsal, S5 (1c18cc6) | NFR-05, FR-30 | f971297 | planned: repeated TC-30b wdt step inside ON pulses | - |
| BUG-008 | Motor pin back HIGH 231 ms across a scan-stall restart: safe off undone by the motor task before ESP.restart (B-01/M-08) | P1 | Closed | TC-74, S5 (f38ed18) | NFR-05, FR-30 | - | TC-74 1 h re-run | TC-74 5abeae2 (S9) |
| BUG-009 | Node restarts by itself on battery at a wake (silent restart loops; counter block skips), dev board with TP4056 into the 5V pin; cause unknown (supply or firmware) | P2 (P1 if seen on the product supply) | Deferred (owner, 2026-11-29; re-check S9 product supply) | TC-14, S4 (fb9fa87 try 1, 5861082 try 4) | FR-14, FR-11 | - | to be defined with the fix | - |
| BUG-010 | Beacon reception 97.2 % (< 99 %) while Wi-Fi association keeps failing (BLE/Wi-Fi coexistence suspected) | P2 | Deferred (S9) | TC-53b, S7 (37f8159) | FR-53, FR-20 | | | |
| BUG-011 | Hub processing time 10.5 ms (5 of 1305 over 10 ms) with the S7 uplink active (rx task blocked by its serial MSG prints suspected) | P2 | Closed (TC-72 7992814) | TC-72, S7 (e44b8a2) | NFR-03, FR-53 | | | |
| BUG-030 | Helmet node detects a removal 9.5-13.5 s late after the first cycle (alert 34.9-38.9 s > 28 s) | P1 (proposed) | Not reproduced (TC-70c PASS 2976460, node log) | TC-70c, S9 (f0a7509, 74860c0) | NFR-01, FR-15 | | TC-70c re-run | |

Product-code defects found in the S1 review are the rows above from BUG-002 on. Spec and test-plan defects are not bugs; they are listed in `docs/s1_conflict_report.md`
for the owner to add to `docs/s0_findings_v1.md` section 4.
