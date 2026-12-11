import Mathlib

def T (n : ℕ) : ℕ :=
  if n % 2 = 0 then n / 2 else 3 * n + 1

theorem collatz_two_steps_mod_four_eq_three (k : ℕ) : T (T (4 * k + 3)) = 6 * k + 5 := by
  have h1 : (4 * k + 3) % 2 = 1 := by omega
  have h2 : T (4 * k + 3) = 12 * k + 10 := by
    unfold T
    rw [if_neg (by omega)]
    omega
  rw [h2]
  unfold T
  rw [if_pos (by omega)]
  omega