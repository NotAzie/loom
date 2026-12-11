def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem odd_step_even_and_halves (n : Nat) (hn : n % 2 = 1) : (3 * n + 1) % 2 = 0 ∧ T (T n) = (3 * n + 1) / 2 := by
  have hTn : T n = 3 * n + 1 := by
    unfold T
    split <;> omega
  have heven : (3 * n + 1) % 2 = 0 := by omega
  refine ⟨heven, ?_⟩
  rw [hTn]
  unfold T
  split <;> omega