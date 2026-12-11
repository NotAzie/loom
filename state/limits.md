# Phase 2 — Limits: measured map of the account

All numbers below were produced by running something on 2026-12-11 between
22:09 and 22:55 IST. Raw per-request evidence: `state/phase2_raw.jsonl`
(written by `measure.py`). Anything not measured is marked **UNVERIFIED**.

## 1. What the account actually is

| Fact | Value | How verified |
|---|---|---|
| Plan tier | PRO (2), status AVAILABLE, abuse clean | `inspect` |
| Models registered | `gemini-auto`, `gemini-4-hydrogen`, `gemini-neon` | `models` |
| Working models | `gemini-auto`, `gemini-4-hydrogen` | replies obtained |
| Broken model | `gemini-neon` ("Deeper analysis") | 4 consecutive error cards |
| Billing bucket | `gemini-4-hydrogen` and `gemini-auto` both debit the Pro bucket | quota delta per request |

**Two meters, both debited per request.** `None-11` (Flash) and `None-4` (Pro) start
each window with identical remaining credits and both decrement on every request, but
they drift apart: a clean 10-request burst moved `None-11` by 32 and `None-4` by 38.
Budget against the worse meter (`None-4`). An earlier note in this file claimed a
single shared pool; that was wrong and is corrected here (evidence: the burst delta in
`state/phase2_raw.jsonl`).

## 2. Windows

- **Five-hour window:** 2400 credits, resets 23:09 IST (epoch 1797010775). This is
  the window the quota RPC reports as *binding* most of the day.
- **Weekly window:** 48384 credits, resets 2026-12-13 12:09 IST.

Measured window switch: the same RPC returned `41744/48384` (weekly), then after
three requests returned `2060/2400` (five-hour). No error was involved — the server
simply starts reporting the tighter window. Consequence: a quota diff taken across
that boundary looks like a 39 676-credit spend and is meaningless. `measure.py` now
records `window` per snapshot and emits `window_switch` instead of a bogus delta.

## 3. Cost per request

Measured samples: **3, 3, 4, 6 credits** for a short prompt, mean **3.8** over a clean
10-request burst (38 credits on the Pro meter). Planning value: **6** (conservative). A request that stalls and times out is **not** billed — confirmed by
quota staying at 2057 before and after the 371 s timeout.

## 4. Latency (17 successful requests)

| metric | seconds |
|---|---|
| min | 3.98 |
| median | 10.97 |
| p90 | 68.81 |
| max | 114.56 |

Bimodal in practice: a fast regime (4–30 s, clean 10-request burst median 9.15 s) and a
slow regime (48–115 s). File-upload prompts were fastest (6.76 s, 12.15 s). Plan Phase 3
wall clock against the slow regime; see §6.

## 5. Per-model availability

| model | usable | evidence |
|---|---|---|
| `gemini-4-hydrogen` | yes | coherent Collatz explanation; burst 3/3 ok at 4.61/48.29/69.02 s |
| `gemini-auto` | yes | many successful replies including all needle and file tests |
| `gemini-neon` | **no** | `I seem to be encountering an error. Can I try something else for you?` then `I encountered an error doing what you asked. Could you try again?` — 4/4 attempts |

## 6. The real failure mode: stalls, not 429s

Ten rapid sequential `gemini-auto` requests, zero delay:

```
0: ok 114.56s 'BURST_0'
1: exception 371.05s TimeoutError
```

That was followed immediately by a second, identical burst which completed **10/10 with
zero stalls** (3.98–28.88 s), so stalls are **not load-correlated** — they are transient
and also occur on single unloaded requests (`gemini-4-hydrogen`, 180 s and 189 s).

**No 429 and no quota error was ever observed in this entire session.** When a generation
goes wrong the web app stalls. The library's own watchdog makes this expensive:

```
[Watchdog] Connection idle for 120.0s (queueing=False). Attempting recovery...
[Recovery] Response not ready, waiting 10s...   (repeated 12x)
[Recovery] Polling for c_... timed out after 120.0s.
```

So one stalled call can burn **240–371 s of wall clock and 0 credits**. Stalls also
happen on single, unloaded requests (`gemini-4-hydrogen`, 180 s and 189 s). Phase 3
must treat wall clock, not credits, as the binding constraint, and must set its
per-call timeout above 371 s or accept this failure class and retry.

## 7. Context ceiling

Needle-in-haystack, planted token `ZEPHYR-8842-QUARTZ`, token placed mid-message:

| depth | ~tokens | recalled |
|---|---|---|
| 8 000 chars | 2k | yes |
| 32 000 chars | 8k | yes |
| 128 000 chars | 32k | yes |
| 250 000 chars | 62k | yes |

**No ceiling and no degradation found up to 250k chars (~62k tokens).** Recall latency
grows with depth (9.6 s → 50.5 s) but was correct every time. The Phase 3 ~40k-token
prompt cap sits comfortably inside the verified range.

## 8. File input

`files=[path]` works for both fixtures and the content is quoted back with a
`[cite: N]` marker:

- `probe.txt` (102 B) → `LOOM TEXT PROBE TOKEN 4471.` correctly read, 12.15 s
- `probe.pdf` (564 B, hand-built valid xref) → `LOOM PDF PROBE TOKEN 9137.` correctly read, 6.76 s

## 9. Failure taxonomy (exact strings)

| String | Trigger | Billed |
|---|---|---|
| `I encountered an error doing what you asked. Could you try again?` | error card as HTTP 200; constant on neon, transient elsewhere | yes |
| `I seem to be encountering an error. Can I try something else for you?` | same class | yes |
| `I'm having a hard time fulfilling your request.` | model-side refusal | yes |
| `TimeoutError` (no message) | stream stalled; watchdog + 120 s recovery poll | no |
| `APIError: Batch execution failed with status code 400` | 2-cookie auth | no |
| `ValueError: Unknown model name: 'gemini-pro'` | model absent from registry | no |

## 10. Cookie lifetime — monitor running, failure time PENDING

`__Secure-1PSIDTS` rotates on **every** run (verified: the persisted value differs
each time, along with `SIDCC`, `__Secure-1PSIDCC`, `__Secure-3PSIDCC`).

- **Verified lower bound: 2.4 hours** of continuous authenticated use from 20:44 to
  23:10 IST with no re-extraction.
- Monitor started 2026-12-11 23:07 IST (`logs/auth_monitor.out`, pid alive), interval
  1800 s, `--stop-on-failure`. Probe 1: `auth_ok`, status `AVAILABLE`.
- Exact time-to-failure is written to `state/cookie_lifetime.jsonl` when it happens,
  together with the failure signature. It is **not yet known** and this document does
  not guess it.

```bash
nohup .venv/bin/python monitor_auth.py --interval 1800 --stop-on-failure \
      > logs/auth_monitor.out 2>&1 &
```

## 11. Budget a supervisor can enforce

- Hard ceiling: **2400 credits / 5 hours**, guard at **85% = 2040 credits**.
- At the conservative 6 credits/call: **340 calls per 5-hour window** (680 at the
  measured 3-credit floor).
- Weekly: 48384 credits ≈ **8064 calls** at 6 credits.
- Phase 3 needs 50 cycles × 4 calls + 40 retry reserve = **240 calls ≈ 1440 credits**,
  which fits inside one guarded 5-hour window with room for ~100 more.
- Wall clock: 240 calls × 48 s median ≈ 3.2 h of pure model time, plus stalls of up
  to 371 s each. **A 50-cycle unattended run will exceed one 5-hour window and cross a
  reset**, so the supervisor must checkpoint and treat a reset as a budget refill, not
  a failure.

Enforcement rule: after every call, decrement a credit counter by 6 and halt at 2040
or on a window-id change.

## Phase 2 gate — OPEN under criteria v2

The original criteria ("count until the first 429", "log which burst index first
fails") are unexecutable: the server never returns 429s and never reports a quota
error. It stalls instead, 240–371 s, unbilled. The rewritten criteria measure stall
behaviour, the credit windows that actually exist, and an enforceable budget. Full
table and the two judgement calls: **`state/phase2_criteria.md`**.

Still UNVERIFIED and deliberately not gate blockers:

1. exact cookie time-to-failure — the monitor is running and will record it;
2. `lake build` verification — **Lean is not installed on this host** (`lake`, `lean`,
   `elan` all MISSING), so the supervisor records `build.status = "unavailable"` and
   promotes nothing. Phase 3's "one lemma survives a real `lake build`" bar therefore
   remains unmet until Lean exists.
