def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

theorem mod4_eq1_three_steps_and_descent :
    (∀ k : Nat, T (T (T (4 * k + 1))) = 3 * k + 1) ∧
    (∀ k : Nat, 0 < k → T (T (T (4 * k + 1))) < 4 * k + 1) := by
  have h_eq : ∀ k : Nat, T (T (T (4 * k + 1))) = 3 * k + 1 := by
    intro k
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
  refine ⟨h_eq, ?_⟩
  intro k hk
  rw [h_eq k]
  omega