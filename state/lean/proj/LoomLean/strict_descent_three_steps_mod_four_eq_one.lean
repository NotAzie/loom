def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem strict_descent_three_steps_mod_four_eq_one (n : Nat) (hmod : n % 4 = 1) (hgt : 1 < n) :
    T (T (T n)) < n := by
  obtain ⟨k, rfl⟩ : ∃ k : Nat, n = 4 * k + 1 := ⟨n / 4, by omega⟩
  have h1 : T (4 * k + 1) = 12 * k + 4 := by
    unfold T
    split <;> omega
  have h2 : T (12 * k + 4) = 6 * k + 2 := by
    unfold T
    split <;> omega
  have h3 : T (6 * k + 2) = 3 * k + 1 := by
    unfold T
    split <;> omega
  rw [h1, h2, h3]
  omega