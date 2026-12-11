import Mathlib

-- Sanity lemma: if the toolchain and Mathlib cache are healthy, this builds.
theorem loom_sanity (n : Nat) : n + 0 = n := by simp
