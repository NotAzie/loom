import Mathlib

def T (n : ℕ) : ℕ :=
  if n % 2 = 0 then n / 2 else 3 * n + 1

theorem collatz_odd_step_eq_and_even (k : ℕ) : T (2 * k + 1) = 6 * k + 4 ∧ Even (T (2 * k + 1)) := by
  have h_mod : (2 * k + 1) % 2 ≠ 0 := by omega
  have h_eq : T (2 * k + 1) = 6 * k + 4 := by
    unfold T
    rw [if_neg h_mod]
    omega
  refine ⟨h_eq, ?_⟩
  rw [h_eq]
  exact ⟨3 * k + 2, by omega⟩