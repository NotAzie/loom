# FAILED tasks

## s5_small_cycles: Verify computationally that the only cycle in the Collatz graph with all entries <= 1000 is 1 -> 4 -> 2 -> 1

- failed after 3 attempts
- last reason: build fail: error: build failed
- cycle: 10
- ts: 2026-12-12T00:47:38+0530

## t12: Prove ReachesOne n for all 1 ≤ n ≤ 16

- failed after 3 attempts
- last reason: build fail: error: build failed
- cycle: 29
- ts: 2026-12-12T00:55:10+0530

## t13: Import LoomLean modules defining T and ReachesOne and prove ReachesOne 1 and ReachesOne 2

- failed after 3 attempts
- last reason: The proof body is `sorry` (`"sorry": true`, `"confidence": 0.0`) and `imports` only lists `["Mathlib"]` without importing the `LoomLean` modules defining `T` and `ReachesOne` as required by the task, leaving `ReachesOne` unbound and the theorem completely unproven.
- cycle: 32
- ts: 2026-12-12T00:55:58+0530

