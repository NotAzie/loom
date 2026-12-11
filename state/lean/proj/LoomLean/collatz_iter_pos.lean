import Mathlib

def collatzT (n : ℕ) : ℕ := if Even n then n / 2 else 3 * n + 1

theorem collatz_iter_pos (n k : ℕ) (hn : 0 < n) : 0 < collatzT^[k] n := by
  induction k generalizing n with
  | zero => exact hn
  | succ k ih =>
    rw [Function.iterate_succ_apply]
    apply ih
    unfold collatzT
    split_ifs with h
    · rcases h with ⟨m, rfl⟩
      omega
    · omega