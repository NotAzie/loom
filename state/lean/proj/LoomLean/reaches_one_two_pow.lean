import Mathlib

def collatzT (n : Nat) : Nat :=
  if n % 2 = 0 then n / 2 else 3 * n + 1

inductive reaches_one : Nat → Prop
  | base : reaches_one 1
  | step (n : Nat) : reaches_one (collatzT n) → reaches_one n

theorem reaches_one_two_pow (m : Nat) : reaches_one (2 ^ m) := by
  induction m with
  | zero =>
    simpa using reaches_one.base
  | succ m ih =>
    apply reaches_one.step
    have hmod : (2 ^ (m + 1)) % 2 = 0 := by
      rw [pow_succ]
      omega
    have hdiv : (2 ^ (m + 1)) / 2 = 2 ^ m := by
      rw [pow_succ]
      omega
    simp [collatzT, hmod, hdiv, ih]