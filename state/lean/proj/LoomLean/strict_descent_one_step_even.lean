def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem strict_descent_one_step_even (n : Nat) (hn : 0 < n) (heven : n % 2 = 0) : T n < n := by
  unfold T
  rw [if_pos heven]
  omega