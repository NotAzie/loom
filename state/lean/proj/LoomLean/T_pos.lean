def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem T_pos (n : Nat) (hn : 0 < n) : 0 < T n := by
  unfold T
  split <;> omega