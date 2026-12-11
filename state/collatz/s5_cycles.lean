import Mathlib

def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

/-- True if n reaches 1, or leaves the window [1,B], within `fuel` steps.
    False only when the orbit stays inside the window for `fuel` steps without
    reaching 1 -- which is what a cycle of length <= fuel would look like. -/
def leaves (B : Nat) : Nat → Nat → Bool
  | 0, _ => false
  | k + 1, n =>
      if n = 1 then true
      else if T n > B then true
      else leaves B k (T n)

theorem no_small_cycles :
    (List.range 1000).all (fun i => leaves 1000 1000 (i + 1)) = true := by
  native_decide

-- the surviving cycle really is a cycle
theorem cycle_1_4_2 : T 1 = 4 ∧ T 4 = 2 ∧ T 2 = 1 := by
  refine ⟨?_, ?_, ?_⟩ <;> decide
