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
| Verification | `run_lake()` runs `lake build`, exit code is truth; if Lean is absent it returns `"unavailable"` and **nothing is promoted** |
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

## What is NOT built or verified

- **No Lean.** `lake`, `lean`, `elan` are all MISSING on this host. Until Lean 4 +
  Mathlib exist, every candidate is demoted and Phase 3's "at least one lemma survives
  a real `lake build`" criterion cannot pass. The supervisor refuses to fake it.
- **No git commits per turn.** This project is not a git repository
  (`fatal: not a git repository`). The loop records blackboard events but does not
  commit; wiring `git commit` needs a repo to exist first.
- **No real 50-cycle run.** That requires Lean and a multi-hour budget window; it has
  not been executed.
- **No build container / network isolation.** The spec's "no network inside the build
  container" needs the container to exist first.
