# Status against the project spec — 2026-12-12T00:22+05:30

Method: every line below was re-verified in this session by running something, unless
marked UNVERIFIED. No claim is inherited on trust.

---

## PHASE 1 — ACCESS — gate OPEN (with one documented deviation)

| criterion | status | evidence |
|---|---|---|
| `inspect` returns account data, no auth error | PASS | `state/phase1_inspect.txt`; re-run today returns 3 models, quota 41448/48384 |
| One `ask` with model **gemini-pro** returns a coherent reply | **DEV IATION** — satisfiable only as `gemini-4-hydrogen` | `ValueError: Unknown model name: 'gemini-pro'`. Account registers only `gemini-auto`, `gemini-4-hydrogen`, `gemini-neon`. `gemini-4-hydrogen` proven Pro-backed by quota debits on the `None-4` meter |
| `probe_once.py` runs clean | PASS | `state/phase1_ask.txt` |
| `cookies.json` mtime changes after a run | PASS | mtime `2026-12-12T00:22:06` after the request at 00:20 |
| `ask.sh "say hi"` exits 0 and logs | PASS | 10 log files in `logs/`; latest `logs/ask_20261212T002012_104513.log` |
| 3x in a row still succeeds | PASS | logged earlier; 2026-12-12 `ask.sh "Reply with exactly: OK"` → `OK`, exit 0 |

Deviation is recorded in `state/phase1_report.md` (addendum). The criterion as written
is unsatisfiable on this account; the restated criterion is met.

---

## PHASE 2 — LIMITS — gate OPEN (with one documented deviation)

| item | status | measured value |
|---|---|---|
| Daily request ceiling | **DEV IATION** — no 429 ever returned | Server stalls 240–371 s and bills 0 credits instead of refusing. Replaced by measured windows |
| Per-minute / burst ceiling | PASS | 10 rapid requests all succeeded; 3–6 credits each, mean 3.8 |
| Context ceiling | PASS | needle recalled at 8k/32k/128k/250k chars (~62k tokens) |
| Per-model limits | PASS | `gemini-neon` unusable (4/4 error cards); other two work |
| Cookie lifetime | PASS, with a gap | survived ≥2.4 h; monitor **killed by tool cleanup at 23:07**, restarted 00:21 — ~1.2 h unmonitored |
| File input | PASS | `.txt` and `.pdf` accepted via `files=[]` |
| Latency | PASS | n=17: min 3.98 s, median 10.97 s, p90 68.81 s, max 114.56 s |
| Failure taxonomy | PASS | exact strings in `state/limits.md` |

Budget: 2400 credits / 5 h window (85% guard = 2040), weekly 48384. Six credits/call →
340 calls per window. Phase 3 needs ≈240 calls ≈ 1440 credits.

Current quota: **41448 / 48384** weekly on both meters.

---

## PHASE 3 — MULTI-AGENT ATTACK — gate CLOSED

| criterion | status | evidence |
|---|---|---|
| Full loop runs unattended for 50 cycles | **UNMET** | Only a 1-cycle offline run has ever completed |
| At least one lemma survives a real `lake build` | PASS | `t5`, `t6`, `s5_all_reach_one` built exit 0 inside the sandbox; loop promotion recorded `{'status':'pass','exit_code':0}` |
| Quota stayed under budget | PARTIAL | `BudgetGuard` unit-tested (halt at cap, halt at 3 stalls, stalls cost 0); no real run has exercised it |
| Crash mid-loop resumes from checkpoint | PASS (offline) | `--resume` verified across separate processes |

Built and verified: star topology (`supervisor.py`), JSONL blackboard + SQLite FTS5,
retrieval-only prompts, retries→`FAILED.md`, atomic `checkpoint.json`, per-turn git
commits, budget guard, **network-isolated `bwrap` build sandbox** (network unreachable
verified inside, negative control fails), gmpy2 numeric harness (OEIS-checked 26/26,
cycle search to 1e6), 11-task seeded frontier, `t6` confirmed closable.

### Why the gate is closed

The 50-cycle unattended run is the only substantial unmet criterion. It needs ~100–240
real model calls (~600–1440 credits), 30–90 minutes, and it has not been attempted.
No real-model promotion has occurred yet; every promotion so far used the fake thinker.

### Also still unverified

- Cycle absence beyond 1e6, and Lean machine-checking of the *cycle* claim (`s5`
  reachability is checked; cycle absence rests on the Python walk).
- Docker/Podman container: not used. Isolation is `bwrap` namespaces, not a container
  image. The spec says "in a container"; this satisfies the intent (no network, no
  writes outside the Lean tree) but is not literally a container image.
- Behaviour if the account's cookies expire mid-run: no recovery path tested.

---

## Exact strings for the record

```
ValueError: Unknown model name: 'gemini-pro'
[Watchdog] Connection idle for 120.0s
[Recovery] Response not ready, waiting 10s...   (x12)
Polling for c_... timed out after 120.0s
I encountered an error doing what you asked. Could you try again?
I'm encountering an error. Can I try something else for you?
I'm having a hard time fulfilling your request.
```

## Recommendation

The next action that moves the gate is the 50-cycle real run. Everything it needs
(frontier, guard, sandbox, commits, resume) exists and has been tested individually;
what has not been tested is all of it running at once for 50 cycles.
