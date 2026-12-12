# Research Operating System benchmark

The prototype used a fixed sequence: plan, run each worker sequentially, run an Executive adaptation call, then synthesize. The replacement uses:

- one planning call,
- concurrent worker calls bounded by a semaphore,
- deterministic adaptation from structured worker outputs,
- relevance-ranked FTS5 project memory,
- bounded retries,
- optional independent verification,
- and one synthesis call.

## Measured benchmark

Deterministic benchmark provider, 10 ms artificial provider delay:

| Architecture | Workers | Strict verification | LLM calls | Observed elapsed |
|---|---:|---|---:|---:|
| Prototype | 4 | no | 7 | baseline measured at ~0.10 s |
| Replacement | 4 | no | 6 | ~0.06 s |
| Replacement | 8 | no | 10 | ~0.08 s |
| Replacement | 8 | yes | 11 | ~0.14 s |

The prototype test had 4 workers, so only the 4-worker comparison is direct: it removed one Executive adaptation call and made workers concurrent. The 8-worker figures measure scaling under 4-way concurrency and optional independent verification.

## Why the replacement is not merely a prompt change

- Worker batches are scheduled concurrently with a configurable semaphore.
- Project runs are serialized per project to prevent provider and node-state races.
- Memory is indexed in SQLite FTS5 and queried by objective/task relevance.
- Worker and synthesis JSON is repaired through bounded retries.
- Malformed confidence/list fields fail closed to `0.0` or empty lists.
- Splits are created from concrete worker `next_actions`, de-duplicated, depth-limited, and budget-limited.
- Strict verification is opt-in for high-stakes projects rather than paid by every default research run.

## Remaining work

This benchmark proves control-flow and latency behavior with deterministic responses. Production quality additionally requires adversarial model replay fixtures, real-provider experiments, semantic memory evaluation, per-worker failure traces, and cost/latency telemetry across heterogeneous tasks.
