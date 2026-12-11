import Mathlib

def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

def iterT : Nat -> Nat -> Nat
  | 0, n => n
  | k + 1, n => iterT k (T n)

def reachesOneIn : Nat -> Nat -> Bool
  | 0, n => n == 1
  | k + 1, n => n == 1 || reachesOneIn k (T n)

def allReachOneUpTo : Nat -> Nat -> Bool
  | _, 0 => true
  | fuel, m + 1 => reachesOneIn fuel (m + 1) && allReachOneUpTo fuel m

theorem small_values_reach_one_le_16 : ∀ n : Nat, 1 ≤ n → n ≤ 16 → ∃ k ≤ 20, iterT k n = 1 := by
  intro n hn1 hn16
  have hcases : n = 1 ∨ n = 2 ∨ n = 3 ∨ n = 4 ∨ n = 5 ∨ n = 6 ∨ n = 7 ∨ n = 8 ∨
                n = 9 ∨ n = 10 ∨ n = 11 ∨ n = 12 ∨ n = 13 ∨ n = 14 ∨ n = 15 ∨ n = 16 := by omega
  rcases hcases with rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl |
                     rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl
  · exact ⟨0, by omega, rfl⟩
  · exact ⟨1, by omega, rfl⟩
  · exact ⟨7, by omega, rfl⟩
  · exact ⟨2, by omega, rfl⟩
  · exact ⟨5, by omega, rfl⟩
  · exact ⟨8, by omega, rfl⟩
  · exact ⟨16, by omega, rfl⟩
  · exact ⟨3, by omega, rfl⟩
  · exact ⟨19, by omega, rfl⟩
  · exact ⟨6, by omega, rfl⟩
  · exact ⟨14, by omega, rfl⟩
  · exact ⟨9, by omega, rfl⟩
  · exact ⟨9, by omega, rfl⟩
  · exact ⟨17, by omega, rfl⟩
  · exact ⟨17, by omega, rfl⟩
  · exact ⟨4, by omega, rfl⟩