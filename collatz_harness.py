#!/usr/bin/env python3
"""Numeric harness for Collatz subgoal s5: stopping times and small cycles.

Three things, all exact integer arithmetic:

  selftest   total stopping times for the first 20 n plus published landmarks,
             compared against OEIS A006577. Fails loudly on any mismatch.
  stopping   scans 1..N, reports the record total stopping time and the largest
             value any trajectory reached; memoised so the scan is O(N) amortised.
  cycles     finds every cycle of the Collatz map whose entries all lie in
             1..B. This is exactly what s5 asserts: the only such cycle is
             1 -> 4 -> 2 -> 1.

The s5 bound (B = 1000) is tiny, but the cycle search is written to scale, so the
same code can be run to 1e6 and the claim strengthened rather than asserted.

gmpy2 is used where it actually pays: exact mpz values for quantities beyond
machine range, and bit_scan1 to strip the factors of two in one operation.
"""
import argparse
import json
import os
import time

import gmpy2

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state")
OUT = os.path.join(STATE, "collatz")

# OEIS A006577: total stopping time of n (steps to reach 1; a(1)=0)
A006577 = {
    1: 0, 2: 1, 3: 7, 4: 2, 5: 5, 6: 8, 7: 16, 8: 3, 9: 19, 10: 6,
    11: 14, 12: 9, 13: 9, 14: 17, 15: 17, 16: 4, 17: 12, 18: 20, 19: 20, 20: 7,
    27: 111, 97: 118, 871: 178, 6171: 261, 77031: 350, 837799: 524,
}


def T(n):
    """One Collatz step. n is a Python int or mpz; returns same kind."""
    return (n >> 1) if (n & 1) == 0 else (3 * n + 1)


def accelerated_odd(n):
    """For odd n: 3n+1 then strip all factors of two, in one shift.

    Equivalent to T applied 2+ times but costs O(1) big-int ops.
    """
    x = 3 * n + 1
    return x >> (gmpy2.bit_scan1(x))


def total_stopping(n, memo=None):
    """Steps to reach 1 under T. Trajectories are recorded and memoised."""
    if memo is None:
        memo = {1: 0}
    if n in memo:
        return memo[n]
    path = []
    x = n
    while x not in memo:
        path.append(x)
        x = T(x)
        if len(path) > 10_000_000:
            raise RuntimeError(f"trajectory from {n} did not reach a known value")
    steps = memo[x]
    for y in reversed(path):
        steps += 1
        memo[y] = steps
    return memo[n]


def find_cycles(bound):
    """All cycles of the Collatz map with every entry in [1, bound].

    Colour 0 = unvisited, 1 = on current walk, 2 = done. A node we can leave the
    window from (T(n) > bound) simply terminates its walk, so no cycle can hide
    outside the window: a cycle with all entries <= bound is a cycle of this
    restricted functional graph, and vice versa.
    """
    color = bytearray(bound + 1)
    cycles = []
    t0 = time.time()
    for start in range(1, bound + 1):
        if color[start]:
            continue
        path = []
        x = start
        while 1 <= x <= bound and color[x] != 2 and color[x] != 1:
            color[x] = 1
            path.append(x)
            x = T(x)
        if 1 <= x <= bound and color[x] == 1:
            i = path.index(x)
            cyc = path[i:]
            # canonical form: rotate so the minimum leads
            j = cyc.index(min(cyc))
            cycles.append(cyc[j:] + cyc[:j])
        for y in path:
            color[y] = 2
    return cycles, time.time() - t0


def cmd_selftest(a):
    memo = {1: 0}
    bad = []
    for n, expect in sorted(A006577.items()):
        got = total_stopping(n, memo)
        if got != expect:
            bad.append({"n": n, "expected": expect, "got": got})
    # accelerated step must agree with slow stepping
    accel_bad = []
    for n in range(1, 5000, 2):
        slow = T(n)
        steps = 1
        while slow % 2 == 0:
            slow //= 2
            steps += 1
        fast = int(accelerated_odd(n))
        if fast != slow:
            accel_bad.append({"n": n, "slow": slow, "fast": fast})
    res = {"checked": len(A006577), "mismatches": bad,
           "accelerated_mismatches": accel_bad[:5], "accord": not bad and not accel_bad}
    print(json.dumps(res, indent=2))
    return 0 if res["accord"] else 1


def cmd_stopping(a):
    memo = {1: 0}
    t0 = time.time()
    best_n, best_steps = 1, 0
    for n in range(1, a.limit + 1):
        s = total_stopping(n, memo)
        if s > best_steps:
            best_n, best_steps = n, s
    # largest value on the record trajectory (exact walk, not memoised)
    max_value, x = 0, best_n
    while x != 1:
        max_value = max(max_value, x)
        x = T(x)
    dt = time.time() - t0
    res = {"limit": a.limit, "record_n": best_n, "record_stopping_time": best_steps,
           "max_value_on_record_trajectory": int(max_value),
           "memo_entries": len(memo), "seconds": round(dt, 2)}
    print(json.dumps(res, indent=2))
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, "stopping.json"), "w"), indent=2)
    return 0


def cmd_cycles(a):
    cycles, dt = find_cycles(a.bound)
    res = {"bound": a.bound, "cycles": cycles, "count": len(cycles),
           "seconds": round(dt, 2)}
    print(json.dumps(res, indent=2))
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, f"cycles_{a.bound}.json"), "w"), indent=2)
    expected = [[1, 4, 2]]
    if a.bound >= 4 and cycles != [c for c in expected if max(c) <= a.bound]:
        print(f"MISMATCH: expected {expected}, got {cycles}")
        return 1
    return 0


def cmd_certify(a):
    """Emit the s5 certificate: every n <= bound reaches 1 within `fuel` steps,
    plus the cycle list. Consumable by a Lean native_decide check."""
    memo = {1: 0}
    rows = []
    for n in range(1, a.bound + 1):
        rows.append([n, total_stopping(n, memo)])
    fuel = max(r[1] for r in rows)
    cycles, _ = find_cycles(a.bound)
    cert = {"bound": a.bound, "fuel": fuel, "cycles": cycles,
            "trajectories": rows,
            "statement": f"every n in 1..{a.bound} reaches 1 in at most {fuel} steps, "
                         f"and the only cycle with entries <= {a.bound} is {cycles}"}
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"s5_certificate_{a.bound}.json")
    json.dump(cert, open(path, "w"), indent=1)
    print(json.dumps({"bound": a.bound, "fuel": fuel, "cycles": cycles,
                      "rows": len(rows), "path": path}, indent=2))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest")
    p = sub.add_parser("stopping"); p.add_argument("--limit", type=int, default=100_000)
    p = sub.add_parser("cycles"); p.add_argument("--bound", type=int, default=1000)
    p = sub.add_parser("certify"); p.add_argument("--bound", type=int, default=1000)
    a = ap.parse_args()
    return {"selftest": cmd_selftest, "stopping": cmd_stopping,
            "cycles": cmd_cycles, "certify": cmd_certify}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main())
