<div align="center">

# Loom

### Browser-backed AI API and autonomous Research Operating System

[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Production-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/SQLite-Persistent-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![License](https://img.shields.io/badge/License-Undeclared-lightgrey)](#license)
[![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS%20%7C%20Windows%20%7C%20Termux-5865F2)](#requirements)

**One host. One API. One interactive CLI.**

Loom keeps browser sessions, provider credentials, memory, jobs, and autonomous research projects on a trusted server while a lightweight CLI controls everything remotely.

[Quickstart](#quickstart) · [Interactive CLI](#interactive-cli) · [Research OS](#research-operating-system) · [API](#api) · [Documentation](#documentation)

</div>

---

## What Loom Provides

<table>
<tr>
<td width="50%" valign="top">

### AI API

- OpenAI-compatible chat and Responses APIs
- Streaming SSE responses
- Durable sessions and memory
- Files, embeddings, search, gems, and media
- Structured outputs and resumable jobs

</td>
<td width="50%" valign="top">

### Research OS

- Executive-led persistent projects
- Hierarchical worker nodes
- Parent-approved expansion requests
- Independent verifier nodes
- Evidence, uncertainty, confidence, and synthesis

</td>
</tr>
<tr>
<td width="50%" valign="top">

### Cross-platform CLI

- Interactive `loom` shell
- Command history and tab completion
- Rich terminal tables and streaming output
- JSON, quiet, and non-TTY modes
- Range-based resumable downloads

</td>
<td width="50%" valign="top">

### Server state

- SQLite project and chat persistence
- Provider/session recovery
- Bounded concurrent projects
- Durable queue and batch execution
- Signed webhook delivery

</td>
</tr>
</table>

## Quickstart

### 1. Install

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

### 2. Start the host

```bash
loom-api serve --host 127.0.0.1 --port 8765
```

For LAN or VPN access:

```bash
loom-api serve --host 0.0.0.0 --port 8765
```

### 3. Connect the CLI

```bash
loom config set url http://127.0.0.1:8765
loom
```

## Interactive CLI

```text
loom 0.2.0
loom › status
loom › project list
loom › session list
loom › chat Hello
loom › /help
loom › exit
```

One-shot commands are equally supported:

```bash
loom status
loom chat "Explain vector clocks"
loom project list
loom job list
loom file list
```

## Research Operating System

```bash
loom project create "Research the safest database migration plan" \
  --budget '{"max_cycles":8,"max_nodes":24,"max_parallel":4,"min_confidence":0.85}' \
  --watch
```

Project management:

```bash
loom project list
loom project show research_...
loom project run research_...
loom project cancel research_...
```

The system persists:

- Executive and worker nodes
- Parent/child relationships
- Expansion permissions
- Evidence and verifier results
- Confidence and unresolved uncertainties
- Syntheses and next actions

Research output is not equivalent to formal proof. Claims should be promoted only with the evidence tier and independent verification they deserve.

## API

Open the local OpenAPI surface:

```text
http://127.0.0.1:8765/docs
```

Send a chat completion:

```bash
curl http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

Primary endpoints:

| Surface | Endpoint |
|---|---|
| Chat | `POST /v1/chat/completions` |
| Responses | `POST /v1/responses` |
| Sessions | `/v1/sessions` |
| Research | `/v1/research/projects` |
| Jobs | `/v1/jobs` |
| Batches | `/v1/batches` |
| Files | `/v1/files` |
| Models | `/v1/models` |
| Health | `/health` |
| Metrics | `/metrics` |

## Architecture

```mermaid
flowchart LR
    C[loom CLI / SDK] -->|REST / SSE| A[Loom API]
    A --> J[Jobs and batches]
    A --> S[SQLite state]
    A --> P[Provider abstraction]
    P --> G[Gemini browser provider]
    G --> B[Browser cookies and account state]
```

The CLI contains no browser automation, provider cookies, agent orchestration, or project database. Browser credentials and research execution remain on the host.

## Authentication

Authentication is optional for local use and recommended outside a trusted network:

```bash
LOOM_REQUIRE_AUTH=1 LOOM_API_KEYS=your-static-admin-key \
loom-api serve --host 0.0.0.0 --port 8765
```

```bash
loom auth login --api-key loom_sk_...
loom status
```

Use HTTPS or a private VPN for remote access.

## Scripting

```bash
loom --json status
loom --json project list
loom --quiet status
LOOM_COMPACT_OUTPUT=1 loom --json project list
NO_COLOR=1 loom status
```

Piped output is plain and non-animated. `NO_COLOR` disables terminal accents.

## Operations

```bash
loom-api migrate
loom-api backup ./loom.sqlite3.backup
curl http://127.0.0.1:8765/health
curl http://127.0.0.1:8765/metrics
curl http://127.0.0.1:8765/v1/stats
```

## Testing

```bash
python -m pytest -q
python -m compileall -q loom_api tests
```

## Documentation

- [CLI guide](docs/CLI.md)
- [API reference](docs/API.md)
- [Research benchmark](docs/RESEARCH_BENCHMARK.md)
- [Capabilities](docs/CAPABILITIES.md)

## Maintainer

Built and maintained by [@NotAzie](https://github.com/NotAzie).

## License

License not yet declared. Add a license before public distribution.
