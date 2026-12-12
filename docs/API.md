# Loom API

A production-oriented HTTP API over a browser-backed AI provider
(`gemini.google.com` through the vendored `gemini-webapi` client).

The surface is OpenAI-compatible, so existing SDKs work unchanged, while native
extensions expose the capabilities the web UI has but OpenAI does not model:
sessions with durable memory, deep research, gems, provider chat history,
quotas, saved media, and candidate replies.

```
python -m loom_api serve --host 127.0.0.1 --port 8765
python -m loom_api doctor          # check cookies / provider reachability
python -m loom_api models          # list models this account offers
```

OpenAPI: `http://127.0.0.1:8765/docs`

---

## Authentication

Authentication is optional by default and enabled by configuration:

| Variable | Meaning |
|---|---|
| `LOOM_REQUIRE_AUTH=1` | reject anonymous requests |
| `LOOM_API_KEYS=k1,k2` | static bearer keys accepted without a database |
| `LOOM_DATA_DIR` | SQLite/uploads/media root (default `./data`) |
| `LOOM_COOKIE_PATH` | session cookie jar (default `./state/cookies.json`) |
| `LOOM_PROVIDER` | `gemini-web` (default) or `fake` (tests) |
| `LOOM_DEFAULT_MODEL` | model used when the request omits one |
| `LOOM_MAX_CONCURRENCY` | parallel provider calls (default 4) |
| `LOOM_MAX_RETRIES` | retries on transient provider failures (default 3) |
| `LOOM_CACHE_ENABLED` / `LOOM_CACHE_TTL_SECONDS` | response cache |
| `LOOM_RATE_LIMIT_RPM` / `LOOM_RATE_LIMIT_BURST` | per-key token bucket |
| `LOOM_JOBS_ENABLED` / `LOOM_JOB_WORKERS` | background jobs |
| `LOOM_AUTO_EXECUTE_TOOLS` | default tool execution policy |
| `LOOM_ALLOW_GUEST` | allow an unauthenticated guest session |
| `LOOM_LOG_LEVEL` / `LOOM_LOG_JSON` | logging |

Send the key as `Authorization: Bearer <key>` or `x-api-key: <key>`.

API keys are created with `POST /v1/keys`, are shown once, and are stored as
SHA-256 hashes. Scopes: `*` (all), `read`, `admin`.

---

## Chat completions

`POST /v1/chat/completions`

Standard OpenAI body: `model`, `messages`, `stream`, `n`, `stop`,
`max_tokens`, `temperature`, `top_p`, `tools`, `tool_choice`,
`response_format`, `seed`, `user`, `metadata`, `presence_penalty`,
`frequency_penalty`.

Loom extensions accepted on the same body:

| Field | Effect |
|---|---|
| `session_id` | continue a durable conversation |
| `session: {new, title, system, gem, temporary}` | create/configure a session |
| `memory` | inject stored facts into the prompt (default `true`) |
| `temporary` | do not leave the chat in provider history |
| `gem` | use a Gemini gem as the system prompt |
| `deep_research` | run a deep research turn |
| `extended_thinking` | request extended thinking where available |
| `candidates` | how many candidate replies to surface |
| `files` | file ids / paths to attach |
| `builtin_tools: true \| ["web_search", ...]` | expose server tools |
| `tools_auto_execute` | override automatic server-side tool execution |
| `tool_executor: "builtin" \| "none"` | disable local execution |
| `cache` | allow the response cache (default `true`) |
| `retries` | per-request retry budget |
| `timeout` | per-request upstream timeout |
| `extra_instructions` | additional system text |

Example:

```bash
curl -s http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer loom_sk_...' \
  -d '{
    "model": "gemini-auto",
    "messages": [{"role": "user", "content": "Explain vector clocks in two paragraphs."}]
  }'
```

Response is `chat.completion` with `choices[].message`, `usage`, and a `loom`
block containing `cid/rid/rcid`, thoughts, citations, saved media, candidate
list, cache flag, latency, tool rounds and the session id.

### Streaming

Set `"stream": true` to receive SSE:

```
data: {"object":"chat.completion.chunk", ...}
data: {"object":"chat.completion.chunk", ...}
data: [DONE]
```

Text is streamed in provider deltas. Requests that need a tool loop or a
validated JSON document are buffered and emitted as chunks after the final
document is known; the wire format is identical.

### Autonomous Research Operating System

`POST /v1/research/projects` creates a persistent project and runs the Executive-led reasoning tree synchronously. Add `?background=true` to queue it as a durable job instead.

```json
{
  "objective": "Determine the safest migration plan",
  "budget": {"max_cycles": 8, "max_nodes": 24, "min_confidence": 0.85}
}
```

The Executive persists one project-level plan, creates independent worker nodes, receives structured summaries, stores verified findings separately from conversations, and synthesizes a final answer. Workers may request specialist branches; the parent or Executive resolves those requests through persisted permissions. Independent verifier nodes check evidence claims, and synthesis reports verified, rejected, uncertain, and contradictory evidence separately.

Projects expose their strategy, hierarchy, confidence, uncertainties, permissions, evidence ledger, and project memory:

```
GET    /v1/research/projects
GET    /v1/research/projects/{id}
POST   /v1/research/projects/{id}/run
DELETE /v1/research/projects/{id}
```

Worker and Executive state survives process restarts. Branch conversations remain temporary, while findings, decisions, hypotheses, evidence, and synthesis are retained in SQLite project memory.

### Sessions and memory

```
POST   /v1/sessions                 {"title","system","gem","model","temporary"}
GET    /v1/sessions
GET    /v1/sessions/{id}            includes messages
PATCH  /v1/sessions/{id}
DELETE /v1/sessions/{id}            also deletes the provider chat
GET    /v1/sessions/{id}/messages
GET    /v1/sessions/{id}/memory
PUT    /v1/sessions/{id}/memory/{key}   {"value": "..."}
DELETE /v1/sessions/{id}/memory?key=...
```

A session stores the provider `cid/rid/rcid`, so context survives process
restarts. If the provider conversation is lost, the last stored transcript is
replayed automatically. Memory entries are injected into every turn.

### Tools / function calling

The web provider has no native function-calling protocol, so Loom emulates it:
tools are rendered as JSON Schema, the model is asked to reply with
`{"tool_calls":[...]}`, the server executes calls, feeds observations back, and
returns the final answer. The client sees the standard OpenAI `tool_calls`
shape.

Built-in tools: `get_time`, `calculator`, `http_fetch` (public hosts only),
`file_read`/`file_write` (sandboxed under `data/tools`), `memory_set`/`memory_get`,
`web_search`.

```json
{
  "messages": [{"role":"user","content":"What is 2^32? Use a tool."}],
  "builtin_tools": true
}
```

Client-defined tools whose names are not registered are returned to the caller
instead of being executed (`finish_reason: "tool_calls"`). Set
`tools_auto_execute: false` to force that behavior.

### Structured output

`response_format` supports `text`, `json_object`, and `json_schema` in the
OpenAI shape (`{"type":"json_schema","json_schema":{"name","schema","strict"}}`).

Loom extracts the JSON document from the reply, validates it against the
schema, and on failure sends the model the validation errors and asks for a
corrected document (`LOOM_JSON_REPAIR_ATTEMPTS`, default 2). An unrecoverable
document returns HTTP 400 with the validation errors.

### Caching and idempotency

Stateless non-streaming requests are cached by model + messages + tools +
response format + `n`. The cache is SQLite-backed, TTL-bounded, LRU-evicted, and
can be inspected/cleared at `/v1/cache/stats` and `/v1/cache/clear`.

Send `Idempotency-Key: <value>` on `POST` calls to replay the same response for
24 hours (chat, images, video, audio, speech).

---

## Native endpoints

| Endpoint | Purpose |
|---|---|
| `GET /v1/models` | models discovered from the account, plus aliases |
| `GET /v1/models/{id}` | one model card |
| `POST /v1/completions` | legacy text completion |
| `POST /v1/responses` | modern Responses-style surface (stream/background) |
| `POST /v1/embeddings` | deterministic local embeddings (see limitations) |
| `POST /v1/images/generations` | text-to-image |
| `POST /v1/images/edits` | image editing (multipart or JSON) |
| `POST /v1/videos/generations` | text-to-video |
| `POST /v1/audio/generations` | generated audio/music |
| `POST /v1/audio/speech` | read text aloud via generation |
| `POST /v1/audio/transcriptions` | audio transcription via multimodal prompt |
| `POST /v1/audio/translations` | transcribe + translate to English |
| `POST /v1/moderations` | model classification with a local heuristic fallback |
| `POST /v1/tokenize` | approximate token boundaries and counts |
| `POST /v1/search` | grounded answer + citations |
| `POST /v1/research` | deep research (`?background=true` for a job) |
| `GET /v1/gems`, `POST`, `PATCH`, `DELETE` | Gemini gems |
| `GET /v1/quotas` | account quotas / usage / abuse status |
| `GET /v1/usage` | per-model request and token accounting |
| `GET /v1/provider/chats` | provider-side chat history |
| `GET /v1/provider/chats/{cid}` | read one provider chat |
| `DELETE /v1/provider/chats/{cid}` | delete one provider chat |
| `GET /v1/stats`, `GET /metrics` | metrics in JSON / Prometheus format |
| `GET /health` | liveness + provider readiness |

### Files and media

```
POST   /v1/files                    multipart file upload (or JSON base64)
GET    /v1/files                    list
GET    /v1/files/{id}
GET    /v1/files/{id}/content       download
DELETE /v1/files/{id}
GET    /v1/media                    generated media
GET    /v1/media/{id}               download
DELETE /v1/media/{id}
```

Uploaded files can be referenced in messages by id, path, or a `data:` URL.
Generated images/videos/audio are saved under `data/media` and referenced by a
stable `/v1/media/{id}` URL in `loom.media` and in the media response bodies.

### Jobs

Long-running work can be queued:

```bash
curl -s http://127.0.0.1:8765/v1/jobs \
  -H 'Content-Type: application/json' \
  -d '{"kind":"research","request":{"prompt":"State of small language models"}}'
```

Kinds: `chat`, `image`, `video`, `audio`, `research`, `transcription`.
`GET /v1/jobs`, `GET /v1/jobs/{id}`, `DELETE /v1/jobs/{id}` (cancel).
Jobs are durable across restarts and can deliver a best-effort webhook.

### Batches

```bash
# 1. upload JSONL
curl -s http://127.0.0.1:8765/v1/files \
  -F purpose=batch -F file=@requests.jsonl

# 2. create
curl -s http://127.0.0.1:8765/v1/batches \
  -H 'Content-Type: application/json' \
  -d '{"input_file_id":"file_...","endpoint":"/v1/chat/completions"}'
```

JSONL lines: `{"custom_id":"...","method":"POST","url":"/v1/chat/completions","body":{...}}`.
Supported endpoints: chat completions, legacy completions, embeddings. Results
are written to `output_file_id`; per-line failures go to `error_file_id`.

---

## Errors

OpenAI-style:

```json
{"error":{"message":"...","type":"invalid_request_error","code":"...","details":{}}}
```

Statuses: 400 invalid request / invalid structured output, 401 auth, 403 scope,
404 missing, 429 rate limit (with `Retry-After`), 501 unsupported, 502 provider
error, 503 provider/auth unavailable, 504 upstream timeout, 500 internal.

Provider failures are retried with exponential backoff; auth failures trigger a
cookie-jar reload before retrying. Every response carries `x-request-id`.

---

## Python SDK

```python
from loom_api.sdk import LoomClient, AsyncLoomClient

client = LoomClient("http://127.0.0.1:8765", api_key="loom_sk_...")

print(client.chat(model="gemini-auto",
                  messages=[{"role": "user", "content": "hello"}]))

for chunk in client.stream(model="gemini-auto",
                           messages=[{"role": "user", "content": "stream"}]):
    print(chunk["choices"][0]["delta"].get("content") or "", end="")

session = client.create_session(title="notes", system="Be concise.")
client.chat(session_id=session["id"],
            messages=[{"role": "user", "content": "remember: my fruit is mango"}])
client.set_memory(session["id"], "fruit", "mango")
```

The official OpenAI Python/JS SDKs also work by pointing `base_url` at
`http://127.0.0.1:8765/v1`.

---

## Operational notes

* The SQLite database (`data/loom.sqlite3`) holds sessions, messages, memory,
  files, media metadata, jobs, batches, keys, usage and cache. Back it up with
  `sqlite3 data/loom.sqlite3 ".backup backup.sqlite3"`.
* One provider account backs the process. Concurrency and quota are bounded by
  Google's account limits; the local semaphore only prevents self-inflicted
  stampedes.
* Bind to `127.0.0.1` unless you enable authentication. Admin routes are open
  when auth is disabled by design.
* Run behind a reverse proxy for TLS and request-size limits in production.
* See `docs/CAPABILITIES.md` for the complete audit, including the small set of
  capabilities that are impossible to expose through a browser session and the
  closest achievable alternatives implemented here.
