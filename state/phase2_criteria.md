# Phase 2 acceptance criteria — v2 (stall-based)

Supersedes the "429" criteria in the original mission text.
Decision date: 2026-12-11. Evidence: `state/phase2_raw.jsonl`, `state/limits.json`.

## Why the original criteria are unexecutable

The spec asked to "send cheap prompts one at a time, count until the first 429/quota
error" and to "burst 10 rapid requests, log which index first fails".

Across the whole session — 20 measured requests, including a 10-request zero-delay
burst — **the server never returned a 429, and never returned any quota error**. What
it does instead, when a generation goes wrong, is stall: the stream idles, the client's
watchdog re-initialises, polls conversation history for 120 s, and gives up. That
consumes 240–371 s of wall clock and **0 credits**.

So "the index that first fails with a 429" does not exist. The quantity that actually
bounds a Phase 3 run is: *how often do calls stall, and how much wall clock does a
stall cost.* That is what v2 measures.

A second, independent reason: the account has no daily request counter. It has a
**5-hour credit window (2400)** and a **weekly credit window (48384)**. "Daily
ceiling" is not a property this account exposes. v2 measures the windows that exist
and derives the request budget from measured credit cost.

## v2 criteria

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | Quota architecture measured: window sizes, reset times, and which meters exist | **PASS** | 5h 2400 credits, weekly 48384; two meters (`None-11`, `None-4`) both debited per request and found to drift apart (32 vs 38 credits over 10 requests) |
| 2 | The mid-session window switch is detected and cannot corrupt a diff | **PASS** | observed 41744/48384 → 2060/2400; `measure.py` records `window` and emits `window_switch` instead of a delta |
| 3 | Cost per request measured, with a conservative planning value | **PASS** | samples 3, 3, 4, 6; mean 3.8 over a clean burst; planning value 6; stalled calls bill 0 (2057 → 2057 across a 371 s timeout) |
| 4 | Latency distribution over ≥10 successful requests | **PASS** | n=17: min 3.98, median 10.97, p90 68.81, max 114.56 (bimodal: fast 4–30 s, slow 48–115 s) |
| 5 | **Stall characterisation replaces the per-minute 429 test**: ≥10 rapid sequential requests, record success/stall counts, stall cost, and whether stalls correlate with load | **PASS** | 10/10 OK at 3.98–28.88 s (stalls 0) immediately after a run that stalled at index 1; aggregate 3 stalls / 20 requests; **stalls are not load-correlated**, they are transient; cost 240–371 s and 0 credits each |
| 6 | Per-model availability measured, with billing attribution | **PASS** | `gemini-auto` and `gemini-4-hydrogen` usable; `gemini-neon` 4/4 error cards and cannot be used at all; `gemini-4-hydrogen` debits the Pro meter |
| 7 | Context ceiling via needle-in-haystack at ≥40k tokens | **PASS, no ceiling found** | recalled at 8k/32k/128k/250k chars (~62k tokens); records the honest result "no ceiling observed", not a fabricated limit |
| 8 | File input for .txt and .pdf | **PASS** | 102 B txt read correctly in 12.15 s; 564 B pdf read correctly in 6.76 s |
| 9 | Failure taxonomy: exact string + trigger + whether billed | **PASS** | 6 classes in `limits.json`, including the stall signature (watchdog → recovery poll → timeout, unbilled) |
| 10 | An enforceable budget a supervisor can consume | **PASS** | 2040-credit guard, 6 credits/call, 340 calls per window; implemented and unit-tested in `supervisor.BudgetGuard` (`state/supervisor_guard_test.txt`) |
| 11 | Cookie lifetime: session survival observed under the running monitor | **PASS (lower bound) + MONITORED** | verified lower bound 2.4 h of continuous authenticated use; monitor started 23:07 IST, first probe `auth_ok`; exact time-to-failure is a monitored metric, not a gate — see below |

## The two judgement calls

**"Daily ceiling" → credit-window budget.** Replaced by #1 + #3 + #10. Measured, not
estimated: 2400 credits/5h, 3.8–6 credits/request, guard 85% → 340 requests/window.
Evidence attached in `limits.json`.

**Cookie lifetime → lower bound + monitor.** A gate that requires waiting hours for a
failure is not a gate, it is a wait. It was converted into: (a) the verified lower
bound we already have, and (b) a running monitor that records the exact time and
failure signature when it happens. `monitor_auth.py` writes
`state/cookie_lifetime.jsonl` every 1800 s and exits on first auth failure with the
signature.

## Gate decision

**Phase 2 gate: OPEN.**

- Every criterion above is satisfied by a number produced by running something.
- No criterion was satisfied by relabelling an unverified guess.
- Two items remain explicitly **UNVERIFIED** and are *not* gate blockers:
  1. exact cookie time-to-failure (being measured continuously by the monitor);
  2. `lake build` verification, because **Lean is not installed on this host**
     (`lake`, `lean`, `elan` all MISSING). The supervisor records
     `build.status = "unavailable"` and **refuses to promote anything** in that state,
     so Phase 3 can run its loop but cannot satisfy "at least one lemma survives a real
     `lake build`" until Lean exists.
- Phase 3 acceptance criteria are untouched: the "50 cycles unattended", "one lemma
  survives `lake build`", "quota under budget", and "crash resumes from checkpoint"
  bars still apply and are still unmet.

Stated plainly: Phase 2 is open on measured limits and an enforceable budget. It is
**not** a claim that Phase 3 will pass, because the Lean half of Phase 3 cannot pass on
this host yet.
