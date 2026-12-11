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

## t23: Prove strict descent after 2 steps for odd n ≡ 1 (mod 4) with n > 1 using core Nat and omega

- failed after 3 attempts
- last reason: The submitted lemma proves the negation/counterexample (`∃ n : Nat, n % 4 = 1 ∧ 1 < n ∧ ¬ (T (T n) < n)`) rather than advancing the assigned task ('Prove strict descent after 2 steps for odd n ≡ 1 (mod 4) with n > 1'), because the task specification itself is mathematically false for the standard Collatz map T (for n = 5, T(T(5)) = 8 > 5; strict descent under T takes 3 steps, already proved in t17, whereas 2 steps holds only under the accelerated map T'(n) = (3n+1)/2). Additionally, the payload includes `"sorry": true` and `"confidence": 0.0`. The supervisor must issue a task correction (e.g., to 3 steps under T, or 2 steps under the accelerated map, or close t23 as duplicate/invalid) before this can pass.
- cycle: 40
- ts: 2026-12-12T00:58:06+0530

## t24: Prove 3-step bound T (T (T n)) < 2 * n for odd n ≡ 3 (mod 4) using core Nat and omega

- failed after 3 attempts
- last reason: The claimed inequality T (T (T n)) < 2 * n is mathematically false for every n ≡ 3 (mod 4): writing n = 4k + 3 gives T(n) = 12k + 10, T(12k + 10) = 6k + 5 (odd), and T(6k + 5) = 18k + 16 > 8k + 6 = 2n (for example, n = 3 yields T(T(T(3))) = 16 > 6). Consequently, the final `omega` tactic fails to close the goal.
- cycle: 43
- ts: 2026-12-12T00:58:50+0530

