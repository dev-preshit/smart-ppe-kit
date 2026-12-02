# Release checklist (S9, end of project)

DRAFT 1, 2026-12-01. Follows test plan 5.6 "Release (end of S9)" with the fast-track decisions. Each line gets the commit,
the evidence and who did it. R3 scope waits for the owner answer (S9 report 1 Q2).

## A. Before the release commit
- [ ] S8 PR (dashboard) merged into develop; S9 merges origin/develop (merge, no rebase)
- [ ] S9 rows in test_logs/summary_s9.csv: TC-70, TC-71, TC-80 (and TC-77 BLOCKED, done 910e30b)
- [ ] check_traceability --sprint S9 PASS; check_traceability (all) PASS
- [ ] Residual-risk list final (docs/s9_residual_risk.md, no PENDING left)
- [ ] TC-80 report final (docs/s9_tc80_battery.md, hub numbers in)
- [ ] S9 PR feature/s9-integration -> develop, merged by Preshit

## B. On develop (the release commit)
- [ ] Host suite `make test`: failed=0
- [ ] Tool tests: OK
- [ ] Clean builds: node release (foot, glove, helmet) and hub release, no PPE_TEST_HOOKS text inside (TC-78)
- [ ] check_traceability: 100 % (TC-81)
- [ ] Pattern secret scan (tools/secret_scan.sh) PASS
- [ ] Key-file scan over all commits by Preshit (TC-42) PASS
- [ ] R3: scope as decided (report 1 Q2), logged

## C. Release (Preshit)
- [ ] Owner sign-off
- [ ] Merge develop -> main
- [ ] Release tag on main (name chosen by Preshit)
- [ ] Missing sprint tags s2-done, s3-done, s5-done: Preshit decides (make or leave)

## D. Presentation (2026-12-03)
- [ ] dashboard/ demo works on the PC (tested deliverable; fallback if the web app check fails)
- [ ] Residual-risk list in the slides
