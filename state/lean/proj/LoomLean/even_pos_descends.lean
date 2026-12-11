def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem even_pos_descends (n : Nat) (hpos : 0 < n) (heven : n % 2 = 0) : T n < n := by
  unfold T
  split <;> omega