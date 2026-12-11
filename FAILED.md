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

## t18: Define self-contained T and ReachesOne and prove base cases 1 and 2

- failed after 3 attempts
- last reason: The candidate repeats the exact same Lean definitions (`def T (n : ℕ) ...` and `def ReachesOne (n : ℕ) ...`) and `imports: ["Mathlib"]` that already failed to compile in seq 210 (`failed to synthesize instance of type class OfNat ℕ 0`, `HMod ℕ Nat ℕ`, `HPow (?m.13 → ?m.13) (List ℕ) ?m.18`) because the build harness does not emit `import Mathlib` at the top of the generated `.lean` file (line 1 of the file is `def T ...`, where `ℕ` is unbound/treated as an auto-bound implicit variable rather than `Nat`). Changing `decide` to `simp [T]` does not fix the missing `Nat` / `Function.iterate` environment.
- cycle: 36
- ts: 2026-12-12T00:57:16+0530

