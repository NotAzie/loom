# Phase 3 supervisor — built and tested offline

`supervisor.py` — star-topology supervisor with a stall-aware budget guard and
checkpointing. Role instructions live in `roles/*.md`, one file per agent.

## What it owns

| Concern | Implementation |
|---|---|
| Topology | agents are called only by the supervisor and read only retrieved blackboard events; no agent-to-agent channel exists in the code |
| Frontier | `state/frontier.txt`, tab-separated, atomic rewrite; `next_ready()` only returns tasks whose deps are all `promoted` |
| Memory | `state/blackboard.jsonl` append-only (one JSON object per event, monotonic `seq`) + SQLite FTS5 index in `state/blackboard.db` |
| Retrieval-only prompts | `assemble()` pulls at most 12 FTS-matched events and hard-truncates at 160 000 chars (~40k tokens) |
| Verification | `run_lake(module)` runs `lake build LoomLean.<module>` **inside a network-isolated sandbox** against the project-local Lean 4.36.0 + Mathlib v4.36.0; exit code is truth. If Lean or the sandbox is unavailable it returns `"unavailable"` and **nothing is promoted** |
| Git | `git_commit()` commits the turn after every cycle; skips cleanly outside a repo |
| Retries | 1 initial + 2 retries per task, then the task is marked `failed`, written to `FAILED.md`, and the loop moves on |
| Checkpointing | `state/checkpoint.json` after every cycle: cycle number, full frontier, budget state, retry counts, sha256 digest; written atomically via tmp+replace |
| Resume | `--resume` restores frontier, budget and retry counts, clears a prior halt, and continues cycle numbering |

## The budget guard (stall-aware)

Grounded in the measured numbers, not the spec's guesses:

- `credit_cap = 2040` — 85% of the measured 2400-credit 5-hour window.
- `cost_per_call = 6` — conservative end of the measured 3.8–6 credit range.
- `call_timeout = 900` — 15 minutes per call, per spec, and above the observed 371 s
  worst stall so a stall is survivable rather than fatal.
- A **stall** charges **0 credits** (measured: a 371 s timeout left the meter at 2057)
  but consumes a stall strike and adds its wall clock to `stall_wall_s`.
- Halt axes: credits ≥ cap, **12 total stalls**, 3 consecutive stalls, or a wall
  deadline. Consecutive stalls also trigger `120 s × 2^(n-2)` backoff (capped at 900 s)
  so a stall storm cannot silently eat a window.
- **Window refill**: the guard keys on `total@reset_time` from the quota RPC. When the
  5-hour window rolls over, credits and stalls reset and the event is logged — a reset
  is a refill, not a failure.

## Verification actually run

1. **Guard unit test** (`state/supervisor_guard_test.txt`):
   - credit cap halts at exactly the cap (12/12 → `False, 'credit cap: spent 12 of 12'`);
   - stall guard halts on the 4th attempt (`3 stalls over 900s`), with backoff 0 → 120 s → 240 s;
   - stalls spend 0 credits (900 s of stall wall clock, 0 credits);
   - a window-id change refills credits to 0 and logs it.
2. **Offline loop test** (`--fake`, 2 cycles): dispatch → thinker → critic → `lake build`
   → `unavailable` → demote → checkpoint. Frontier and checkpoint inspected after.
   No quota spent.
3. **Resume test** (`--fake --resume`, 2 cycles): resumed at cycle 2, continued to
   cycles 3–4, retry count survived the process boundary, the 3rd attempt wrote
   `FAILED.md`, and the dependency-deadlock halt fired correctly.
4. Fake-run artifacts moved to `state/testrun/` so a real run starts clean.

## Verification environment (installed this session)

- **Lean 4.36.0**, installed by elan into `state/lean/.elan` — nothing in `$HOME`.
- **Mathlib pinned to v4.36.0**, resolved commit `fc4f59e577feb1a4956671bc04ac18aaaf8cd842`,
  recorded in `state/lean/proj/lake-manifest.json`.
- Mathlib prebuilt cache fetched (9117 files), so a lemma builds in ~10–20 s rather
  than requiring a multi-hour Mathlib build.
- `lake build` on the project: **18252 jobs, rc=0** in ~25 s.

### A trap worth recording

A bare `lake build` builds only the library ROOT module. A submodule written to
`LoomLean/<name>.lean` was silently skipped, and a deliberately false lemma
(`(1 : Nat) = 2 := rfl`) reported **`pass`**. The fix is mandatory target naming:
`lake build LoomLean.<name>`. Both directions are verified in
`state/lean_verify_test.txt`: good lemma `pass exit 0`, false lemma `fail exit 1`.

## Network-isolated build sandbox

Every `lake build` runs inside `bwrap` with `--unshare-net`:

```
bwrap --unshare-net --unshare-pid --die-with-parent \
      --ro-bind / / --bind state/lean state/lean \
      --dev /dev --proc /proc --tmpfs /tmp \
      --chdir state/lean/proj \
      -- lake build LoomLean.<module>
```

- `/` is read-only; only `state/lean` is writable, so Lean can write build artifacts
  but cannot touch the rest of the project.
- `--unshare-net` gives the build **no network interfaces at all**. Verified inside:
  `bash: connect: Network is unreachable`.
- `--unshare-pid` + `--die-with-parent` mean no leaked build processes.
- **Fail-closed.** `verify_sandbox()` probes `/dev/tcp/1.1.1.1/443` before any build; if
  the connection succeeds, or if neither `bwrap` nor `unshare` exists, `run_lake`
  returns `unavailable` and refuses to build rather than building with network access.
- Each build event on the blackboard records `sandbox` and `network_blocked`.

Verified in `state/lean_sandbox_test.txt`:

```
sandbox probe: {'verified': True, 'kind': 'bwrap', 'reason': 'network unreachable'}
GOOD: pass exit 0 | sandbox bwrap | network_blocked True
BAD : fail exit 1 | sandbox bwrap
no tool -> unavailable | refusing to build with network access
```

`unshare -n` is the fallback: it blocks the network but does not isolate the
filesystem. Docker/Podman are installed but unused — a container image would need its
own Lean toolchain, duplicating ~10 GB the project already has.

## What is NOT built or verified

- **No real 50-cycle run.** That needs a real model, a multi-hour budget window and a
  populated frontier; it has not been executed.
- **The cached Mathlib makes builds fast but network-dependent on a fresh clone**
  (`lake exe cache get` needs access to cache.mathlib.org once, outside the sandbox).

## Seeded frontier (real Collatz subgoals)

`state/collatz_seed.json` holds 5 hand-written top-level subgoals, every one a true,
Lean-formalizable statement rather than a restatement of the conjecture:

| id | subgoal |
|---|---|
| `s1_map_def` | define T on Nat and prove totality + parity case split |
| `s2_odd_step_even` | odd n ⇒ 3n+1 even, so the next step must halve |
| `s3_even_descends` | even n > 0 ⇒ T n < n |
| `s4_accelerated_mod4` | T(T(4k+3)) = 6k+5 |
| `s5_small_cycles` | computationally, the only cycle with all entries ≤ 1000 is 1→4→2→1 |

`seed_frontier.py` loads the seeds at depth 0 and makes **one real instructor call** to
decompose them. Result: 5 accepted children at depth 1, no rejections, no dangling
dependencies (`state/frontier.txt`).

**A correction worth recording.** The first version of `s4` claimed
T²(n) = (3n+1)/4 for n ≡ 3 (mod 4). That is false — n=3 gives T²(3)=5, not 2.5. The
instructor's own child `t4` (T(T(4k+3)) = 6k+5) exposed it. The seed was corrected and
the correction logged on the blackboard rather than quietly overwritten.

`t5` was then formalized and built under the sandbox to prove the seeded work is real:
`t5 build: pass exit 0 | sandbox bwrap`.

## s5 numeric harness

`collatz_harness.py` (gmpy2 2.3.2, `requirements.txt`) backs subgoal `s5`:

| command | what it does |
|---|---|
| `selftest` | total stopping times vs 26 OEIS A006577 values; accelerated step vs slow stepping for odd n < 5000 |
| `stopping --limit N` | memoised scan; record stopping time + peak trajectory value |
| `cycles --bound B` | every cycle of the map with all entries in 1..B, via a colouring walk of the restricted functional graph |
| `certify --bound B` | per-n step counts + cycle list, as a certificate a Lean proof can consume |

Results (all re-run, not quoted):

- `selftest`: 26/26 match, 0 mismatches, accelerated == slow. Includes 837799 → 524.
- `cycles --bound 1000`: exactly one cycle, `1 → 4 → 2`. s5's assertion holds.
- `cycles --bound 1000000`: still exactly one cycle, in 0.66 s — the claim is
  strengthened a thousandfold beyond what s5 asks.
- `stopping --limit 1000000`: record n = 837799 with 524 steps and peak value
  2,974,984,576 — independently reproducing the published record.
- `certify --bound 1000`: fuel 178, 1000 trajectories (`state/collatz/`).

The certificate is machine-checked in Lean, not just printed
(`state/collatz/s5_leancheck.lean`):

```lean
theorem s5_all_reach_one :
    (List.range 1000).all (fun i => reachesIn 1 178 (i + 1)) = true := by
  native_decide
```

Builds under the sandbox, and a negative control with fuel 100 **fails**, so the
check is not vacuous. Cycle absence is *not* yet machine-checked in Lean — that part
rests on the exhaustive Python walk.

## First tactic-level task under s1

`seed_frontier.py --focus s1_map_def` got the instructor to emit `t6` (depth 2,
depends on `t1`):

```lean
theorem T_pos (n : Nat) (hn : 0 < n) : 0 < T n
```

Verified closable before being accepted, by building it: `unfold T; split <;> omega`
→ `pass exit 0`. Two of three candidate proofs pass; `unfold T; omega` alone fails,
so the task needs a case split — which is what makes it a real tactic-level task
rather than a one-word `decide`.

## Mid-run cookie-expiry recovery

`auth_recovery.py` keeps a 50-cycle run alive when cookies die partway through.

A critical finding first: `open_client` with a garbage jar **does not raise**. The
library logs `Account status: UNAUTHENTICATED` and returns a working-looking client in
guest mode, so the failure only surfaces much later as an error card. `loom_client.
open_client` now checks `client.account_status` and raises `AuthError` on
UNAUTHENTICATED (hard blocks raise a non-auth error instead, so recovery does not waste
the wait budget on them).

Recovery ladder:
1. rebuild the client from `state/cookies.json` — someone may already have refreshed it;
2. if the jar on disk is unchanged, poll it (cap `LOOM_AUTH_MAX_WAIT`, default 900 s) and
   rebuild the moment it changes;
3. otherwise write `state/AUTH_REQUIRED` and raise `AuthExpired`, so the supervisor saves
   a checkpoint and exits with code 3 instead of crashing mid-cycle.

Wired into both paths: `loom_client.ask` (CLI/`ask.sh`) and `Agent._real` (supervisor),
which rebuilds the client and retries once before declaring the run over.

Verified (`state/auth_recovery_test.txt` and the runs above):

- classification: `AuthError`→auth, `APIError 403`→auth, `APIError 500`→not,
  `asyncio.TimeoutError`→not, `ValueError: Unknown model name`→not;
- jar refreshed externally mid-wait → recovered in 0.6 s;
- permanent failure → `AuthExpired`, `AUTH_REQUIRED` written, wait capped at the budget
  (2 s budget, 20 s poll → gave up at 2.0 s);
- real garbage jar → `AuthError: session unauthenticated after init`; real jar →
  `account_status: AVAILABLE` (regression check);
- supervisor path: one expiry → recovery → `outcome=ok`; total failure → exit code 3,
  checkpoint saved, `auth_halt` on the blackboard.

## s5 cycle claim, machine-checked

`state/collatz/s5_cycles.lean` proves the cycle statement in Lean instead of trusting
the Python walk:

```lean
def leaves (B : Nat) : Nat → Nat → Bool
  | 0, _ => false
  | k + 1, n => if n = 1 then true else if T n > B then true else leaves B k (T n)

theorem no_small_cycles :
    (List.range 1000).all (fun i => leaves 1000 1000 (i + 1)) = true := by
  native_decide

theorem cycle_1_4_2 : T 1 = 4 ∧ T 4 = 2 ∧ T 2 = 1
```

A node on a cycle of length ≤ 1000 confined to [1,1000] can never reach 1 or leave the
window, so `leaves` would return false for it; the theorem says it never does. Combined
with `T 1 = 4 ∧ T 4 = 2 ∧ T 2 = 1`, the only such cycle is 1→4→2→1.

Controls, all run: a doctored map with an extra 7↔9 cycle **fails** the same theorem;
`fuel=5` and `fuel=20` **fail**; `fuel=100` passes because most orbits leave the window
in a few steps. So the check is neither vacuous nor cycle-blind.
