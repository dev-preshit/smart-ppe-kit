# TC-80 Battery (informational, NFR-11): S9 report

2026-12-02, S9 session. Row TC-80 BLOCKED: "hub current not measured, deferred by owner, deadline" (DECISIONS 2026-12-02 S7 report 7 Q1 A).
Test plan TC-80: measure node current asleep, awake and transmitting; hub average current with Wi-Fi; estimate the life
for 1500 mAh and 2200 mAh. Pass = currents measured and the life reported (no limits in this revision).
Only measured numbers are in the "Measured" sections. Every life figure is an ESTIMATE.

## 1. Node: measured (S4, dev board ESP32-C3, TP4056 battery module into the 5V pin, multimeter in series)

| Quantity | Value | Source |
|---|---|---|
| Asleep (deep sleep) | 0.6 mA (most readings) and 1.6 mA (from about 780 s in the same run), 200 mA range, 0.1 mA steps | test_logs/S4/TC-14_e389425_try5_readings.log |
| Asleep, other run | 0.04 mA (try 4) and 1.6 mA (try 3): the runs disagree; "flat below 1 mA" NOT CONFIRMED | DECISIONS 2026-11-28 S4 report 10 Q2 |
| Awake (event, radio on) | 17.4-17.5 mA (5 events) | TC-14 try 5 readings |
| Transmitting | not measured separately: the meter averages, it cannot show the TX peaks. The awake reading includes the 5 copies | - |
| Awake time per event | 26.2-28.4 s by hand (5 events); 27.1 s on the node clock (awake_ms=27102-27103) | A-120; test_logs/S4/TC-09a_ce50d2c.log |
| Awake time per heartbeat wake | 2.101 s every 360 s (node clock, awake_ms=2101) | test_logs/S4/TC-09a_ce50d2c.log |
| FSR node 1 s poll wakes | not measured (power cost of the poll recorded as open, DECISIONS 2026-11-17 D4) | - |

Dev-board note: the asleep current is mostly the board (power LED and regulator likely, not measured), not the C3
(owner deviation TC-14, A-120). A product board would be lower; not measured.

## 2. Node: life ESTIMATE (glove/helmet type; the FSR node's poll wakes are not included)

Model (estimate): average = I_sleep + (I_awake - I_sleep) x duty, duty = 2.101 s / 360 s + events per day x 27.1 s / 86400 s,
I_awake = 17.5 mA. Battery used to 100 % of the rated capacity (no derating, no self-discharge: optimistic).

| I_sleep (measured) | Events per day (assumption) | Average (estimate) | 1500 mAh (estimate) | 2200 mAh (estimate) |
|---|---|---|---|---|
| 0.6 mA | 0 | 0.70 mA | 89 days | 131 days |
| 0.6 mA | 20 | 0.81 mA | 78 days | 114 days |
| 0.6 mA | 100 | 1.23 mA | 51 days | 75 days |
| 1.6 mA | 0 | 1.69 mA | 37 days | 54 days |
| 1.6 mA | 20 | 1.79 mA | 35 days | 51 days |
| 1.6 mA | 100 | 2.19 mA | 28 days | 42 days |

The sleep current decides the life: 0.6 vs 1.6 mA changes it about 2x. The events add little until about 100 per day.

## 3. Hub: NOT MEASURED, BLOCKED by owner

Hub current not measured, BLOCKED by owner: no working battery supply on the bench. S7 try (invalid): hub on 1 Li-ion cell via TP4056 into 5Vin sent no message in 120 s, meter 0.02 A (chip most likely not running; cause not measured); LM2596 on 9 V gave no output. The product needs a proper 5 V boost supply. No hub life estimate is given.

## 4. Not measured / open

- TX peak current (needs a profiler or a shunt and a scope; not available).
- FSR node poll-wake cost.
- Product board (no product board exists).
- BUG-009: the dev node restarted by itself on battery at a wake in 2 of 5 TC-14 tries (supply or firmware, cause unknown).
