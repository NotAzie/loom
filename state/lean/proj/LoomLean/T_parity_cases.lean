def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem T_parity_cases (n : Nat) : (n % 2 = 0 ∧ T n = n / 2) ∨ (n % 2 = 1 ∧ T n = 3 * n + 1) := by
  unfold T
  split <;> omega