import Mathlib

def T (n : Nat) : Nat := if n % 2 = 0 then n / 2 else 3 * n + 1

def reachesIn (target fuel n : Nat) : Bool :=
  match fuel with
  | 0 => n == target
  | k + 1 => if n == target then true else reachesIn target k (T n)

-- s5, machine-checked part: every n in 1..1000 reaches 1 within the certificate's fuel.
theorem s5_all_reach_one :
    (List.range 1000).all (fun i => reachesIn 1 178 (i + 1)) = true := by
  native_decide
