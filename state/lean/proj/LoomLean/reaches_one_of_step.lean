def collatzT (n : Nat) : Nat :=
  if n % 2 = 0 then n / 2 else 3 * n + 1

inductive reaches_one : Nat → Prop
  | base : reaches_one 1
  | step (n : Nat) : reaches_one (collatzT n) → reaches_one n

theorem reaches_one_of_step (n : Nat) (h : reaches_one (collatzT n)) : reaches_one n :=
  reaches_one.step n h