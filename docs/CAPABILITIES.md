# Capability audit

Status legend: **Native** (provider supports it directly), **Adapted**
(implemented over the web UI with a protocol/prompt), **Emulated** (implemented
locally to keep the API contract), **Exposed** (browser data surfaced through
the API), **Impossible** (browser cannot express it; alternative listed).

| Capability | Status | Where | Notes |
|---|---|---|---|
| Text generation | Native | `/v1/chat/completions`, `/v1/completions` | model list discovered per account |
| Streaming (SSE) | Native | `stream: true` | provider text deltas; buffered for tools/JSON |
| Conversation management | Native | `/v1/sessions` | durable `cid/rid/rcid`, survives restart |
| System prompts | Adapted | `messages[system]`, `session.system`, `instructions` | prepended to the provider turn |
| Developer messages | Adapted | `role: developer` | merged into system text |
| Multi-turn context | Native | session id | provider keeps context; transcript replay on loss |
| Temporary chats | Native | `temporary: true` | not written to provider history |
| Candidate replies (`n`) | Native/Adapted | `n`, `loom.candidates` | provider candidates first, extra calls if needed |
| Structured output (JSON) | Adapted | `response_format` | schema in prompt + extraction + validation + repair |
| JSON schema validation | Emulated | `loom_api/structured.py` | practical JSON Schema subset, explicit errors |
| Vision / image input | Native | content parts, `files` | images uploaded to the provider |
| Audio input | Native | `input_audio`, `/transcriptions` | uploaded as a file |
| Video input | Native | `files` | depends on provider support |
| PDF / document input | Native | `files` | handed to the provider uploader |
| Image generation | Native | `/v1/images/generations` | account-tier dependent |
| Image editing | Adapted | `/v1/images/edits` | prompt + attached source image |
| Video generation | Native | `/v1/videos/generations` | Veo availability is account-tier dependent |
| Audio / music generation | Native | `/v1/audio/generations` | generated media saved and served |
| Text-to-speech | Adapted | `/v1/audio/speech` | "read this" generation; no voice clone or exact voice id |
| Transcription (ASR) | Adapted | `/v1/audio/transcriptions` | multimodal prompt, not a dedicated ASR endpoint |
| Translation | Adapted | `/v1/audio/translations` | transcribe + translate |
| Embeddings | Emulated | `/v1/embeddings` | deterministic hashing vectorizer (see limitations) |
| Web search / grounding | Native | `/v1/search`, `web_search` tool | returns answer + citations |
| Citations | Exposed | `loom.citations` | provider citation objects |
| Deep research | Native | `/v1/research`, `deep_research: true` | plan → confirm → wait → report; async via jobs |
| Extended thinking | Native | `extended_thinking: true` | thoughts exposed in `loom.thoughts` |
| Model switching | Native | `model`, `/v1/models` | aliases: `gemini-pro`, `gemini-flash`, `gemini-thinking` |
| Tools / function calling | Adapted | `tools`, `builtin_tools` | JSON tool protocol, OpenAI-shaped result |
| Parallel tool calls | Adapted | `parallel_tool_calls` | executed concurrently in order of observations |
| Built-in tools | Emulated | `loom_api/tools.py` | time, math, HTTP, sandbox files, memory, search |
| Tool sandboxing | Emulated | `data/tools` | path traversal blocked; private networks blocked |
| MCP | Impossible (client-side) | — | expose tools through `tools`/webhook; no MCP client in web UI |
| Plugin / extensibility | Emulated | `ToolRegistry`, provider registry | register handlers/specs or a new provider |
| Session persistence | Emulated | SQLite | sessions, messages, memory, provider ids |
| Memory | Emulated | `/v1/sessions/{id}/memory` | injected every turn; also writable by tools |
| Retries | Emulated | engine | exponential backoff; auth recovery |
| Error recovery | Emulated | engine/provider | typed taxonomy, reconnect on cookie rotation |
| Error cards | Emulated | provider | detected and retried |
| Timeouts | Emulated | request/provider | per-request and global budgets |
| Parallel requests | Emulated | semaphore | bounded by `LOOM_MAX_CONCURRENCY` |
| Batching | Emulated | `/v1/batches` | JSONL in/out, bounded concurrency |
| Background jobs | Emulated | `/v1/jobs` | durable queue, workers, cancel, webhook |
| Long-running research | Native/Emulated | `/v1/research?background=true` | job wrapper around provider research |
| Caching | Emulated | SQLite TTL + LRU | stateless requests only |
| Idempotency | Emulated | `Idempotency-Key` | 24h replay |
| Rate limiting | Emulated | token bucket | per key/IP; upstream limits still apply |
| Usage accounting | Emulated | `/v1/usage` | estimated tokens (no provider tokenizer) |
| Quotas | Exposed | `/v1/quotas` | provider quotas, usage, abuse status |
| Logging | Emulated | `loom.engine/server` | JSON lines, request ids |
| Metrics | Emulated | `/metrics`, `/v1/stats` | Prometheus text + JSON snapshot |
| Health checks | Emulated | `/health` | provider readiness included |
| API keys / scopes | Emulated | `/v1/keys` | hashed at rest, optional static keys |
| CORS | Emulated | middleware | configurable at deployment |
| Unified request/response | Emulated | OpenAI schemas | plus additive `loom` block |
| SDK-friendly interface | Emulated | `loom_api/sdk.py` | sync + async clients; OpenAI SDK compatible |
| OpenAI Responses API | Adapted | `/v1/responses` | text, tools, stream, background |
| Legacy completions | Adapted | `/v1/completions` | stateless or session-backed |
| Moderation | Adapted/Emulated | `/v1/moderations` | model classifier with heuristic fallback |
| Token counting | Emulated | `/v1/tokenize`, usage | word/punctuation split; approximate |
| Prompt caching / KV cache | Impossible | — | browser controls it; Loom cache is response-level |
| Logprobs / probabilities | Impossible | — | web UI exposes no token logprobs |
| Sampling control (temperature/top-p) | Adapted | request fields | mapped to style instructions; not exact sampling |
| Seed reproducibility | Adapted | `seed` | style hint only; not a deterministic RNG |
| Stop sequences | Adapted | `stop` | enforced on the finished text |
| Max tokens | Adapted | `max_tokens` | approximate character budget |
| Presence/frequency penalty | Adapted | request fields | mapped to wording instructions |
| Native tokenizer | Impossible | — | heuristic estimate only |
| Fine-tuning | Impossible | — | not available in the web product |
| Logit bias | Impossible | — | no logit access |
| Custom voices / voice cloning | Impossible | — | closest: descriptive prompt to audio generation |
| Real-time token streaming with timing | Impossible | — | SSE exists, but upstream cadence is opaque |
| Pin / unpin chats | Impossible | — | vendored client exposes no pin RPC; pin in the web UI |
| Share links | Impossible | — | UI-only action |
| Canvas / artifact editing | Impossible | — | not exposed by the client |
| Message-level edit/delete | Impossible | — | only whole-chat delete is exposed |
| Provider-side conversation title changes | Impossible | — | title changes are UI-only |
| Server-side scheduled prompts | Impossible | — | schedule locally with cron calling the API |
| Native batch discount | Impossible | — | batches are orchestration, not billing |
| Guaranteed delivery webhooks | Impossible | — | best-effort retries only |
| Multi-tenant provider accounts | Adapted | one provider per process | run multiple processes/ports for multiple accounts |
| Per-request provider account routing | Emulated | provider registry | extend `create_provider` with an account-aware factory |
| Exact upstream rate-limit headers | Impossible | — | Loom exposes local limits and provider quotas |

## Fundamental browser constraints and the alternatives implemented

### 1. No native function calling
The web endpoint accepts a prompt and returns text; it does not accept a tool
schema or return structured calls.

**Alternative:** a strict JSON tool protocol (`loom_api/tools.py`), executed by
the engine, with observations fed back as user turns. Callers still receive the
OpenAI `tool_calls` shape. Tool loops are bounded by `LOOM_MAX_TOOL_ITERATIONS`.

### 2. No tokenizer, logprobs or sampling controls
The browser UI owns sampling. There is no tokenizer, no logit access, no
temperature/top-p/seed parameters, and no probability stream.

**Alternative:** type-appropriate request fields are accepted for SDK
compatibility; temperature/penalties are mapped to explicit style instructions;
usage is a conservative estimate; stop and length limits are enforced on the
finished text. Anything that requires logits is impossible and is not faked.

### 3. No embedding endpoint
The web product exposes no embedding API.

**Alternative:** `/v1/embeddings` returns deterministic, normalized hashed
n-gram vectors (`loom-embed-hash`). They are stable, dependency-free and useful
for deduplication or lightweight retrieval, but they are **not** semantic
embeddings from Gemini. For semantic vectors, point this API at a real
embedding provider or precompute with one.

### 4. Speech synthesis has no voice id / cloning
Gemini can produce audio, but the browser surface does not expose a TTS API with
named voices, speed control or cloning.

**Alternative:** `/v1/audio/speech` prompts the model to read the supplied text
in a described voice. Output format and availability depend on the account and
model tier. This is generation, not deterministic TTS.

### 5. Streaming is provider-paced
Text arrives in upstream frames. Token-level timing and probabilities are not
available.

**Alternative:** SSE chunks are emitted as deltas arrive. Tool loops and
structured-output requests are buffered, then replayed as chunks, so the wire
format stays uniform. `finish_reason` and usage arrive in the final chunk.

### 6. Chat administration is UI-only
Pin/unpin, share links, rename, canvas/artifact editing and per-message edits
have no RPC in the vendored client. Whole-chat deletion and history reading do.

**Alternative:** `DELETE /v1/provider/chats/{cid}` and
`GET /v1/provider/chats/{cid}` cover the exposed operations. Everything else
must be done in the browser. Loom's own sessions provide rename, delete,
message history and memory independent of the provider.

### 7. One browser account per process
All requests share one cookie jar and one Google account quota.

**Alternative:** run one process per account and route at a gateway, or extend
`loom_api/provider/__init__.py` with an account-aware provider factory. The
provider interface already isolates credentials per instance.

### 8. Upstream limits are authoritative
Local rate limiting protects the process but cannot raise Google's limits.

**Alternative:** quotas are exposed at `/v1/quotas`; provider 429s are mapped to
429 with `Retry-After`; retries use exponential backoff; auth rotation triggers
a cookie-jar reload. Batch/job concurrency is bounded.

## What is intentionally *not* claimed

* Embeddings are not semantic Gemini embeddings.
* Moderation is not a dedicated safety classifier; it is a model prompt with a
  conservative local fallback.
* Token counts are estimates, not tokenizer output.
* Tool execution happens in this process and is only as sandboxed as the
  configuration (`data/tools`, public-network HTTP). Do not enable dangerous
  tools for untrusted callers.
* Idempotency stores responses for 24 hours keyed by caller-supplied header; it
  is not a distributed exactly-once guarantee.
* Webhooks are best-effort, not transactional.

## Verification

The repository ships a test suite that exercises the full HTTP surface against a
deterministic fake provider:

```
.venv/bin/python -m pytest tests -q
```

It covers chat, streaming, sessions, memory, tools, JSON mode, caching,
embeddings, file upload/download/delete, jobs, batches, search, moderation,
tokenization, idempotency, auth, scopes and the error taxonomy. The real
provider is exercised with:

```
.venv/bin/python -m loom_api doctor
.venv/bin/python -m loom_api models
```

Live smoke tests used during development verified non-streaming chat, SSE
streaming, model discovery, provider metadata (`cid/rid/rcid`) and that
`temporary: true` requests do not appear in Gemini chat history.
