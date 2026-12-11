def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem accelerated_mod4_two_steps (k : Nat) : T (T (4 * k + 3)) = 6 * k + 5 := by
  have h1 : T (4 * k + 3) = 12 * k + 10 := by
    unfold T
    split <;> omega
  rw [h1]
  unfold T
  split <;> omega