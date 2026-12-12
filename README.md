# Loom

**A browser-backed AI API and autonomous Research Operating System.**

Loom runs the engine on a trusted host and exposes it through an OpenAI-compatible HTTP API and a professional cross-platform CLI. Research projects, browser sessions, credentials, memory, jobs, and evidence remain on the server.

## Highlights

- OpenAI-compatible chat, Responses, completions, embeddings, files, and SSE streaming
- Durable chat sessions, memory, jobs, batches, cache, and provider history
- Autonomous hierarchical research projects with persistent nodes and evidence
- Parent-approved branch expansion and independent verification nodes
- Gemini browser-provider integration with citations and generated media
- Interactive `loom` CLI with history, completion, JSON output, polling, and reconnects
- SQLite-backed state and signed webhook delivery

## Requirements

- Python 3.11+
- A Gemini browser session and valid account cookies for the real provider
- SQLite, included with Python
- Linux, macOS, Windows, WSL, or Android Termux

## Install

```bash
python -m pip install --user pipx
pipx install loom-api
```

Alternative:

```bash
python -m pip install --user loom-api
```

For a source checkout:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e .
```

## Start the host

```bash
loom-api serve --host 127.0.0.1 --port 8765
```

For LAN or VPN access:

```bash
loom-api serve --host 0.0.0.0 --port 8765
```

Check readiness:

```bash
loom status
loom-api doctor
```

## Use Loom

```bash
loom config set url http://127.0.0.1:8765
loom
```

Example interactive session:

```text
loom › status
loom › project list
loom › project create "Study database migration safety" --watch
loom › session list
loom › exit
```

One-shot commands:

```bash
loom chat "Explain vector clocks"
loom project list
loom project show research_...
loom job list
loom file upload report.pdf --purpose assistants
loom file download file_... ./report.pdf
```

JSON and quiet modes:

```bash
loom --json status
loom --json project list
loom --quiet status
NO_COLOR=1 loom status
```

## Research Operating System

```bash
loom project create "Research the options for migrating this database" \
  --budget '{"max_cycles":8,"max_nodes":24,"max_parallel":4,"min_confidence":0.85}' \
  --watch
```

A project can contain:

- An Executive node that plans and allocates resources
- Specialized worker nodes with bounded objectives
- Parent-approved expansion permissions
- Independent verifier nodes
- A structured evidence ledger
- Persistent synthesis and unresolved uncertainties

Research output is not equivalent to formal proof. Evidence status, verifier confidence, citations, and independent reproduction requirements must be reported explicitly.

## API

The REST API is OpenAI-compatible at `/v1`.

```bash
curl http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

OpenAPI documentation:

```text
http://127.0.0.1:8765/docs
```

## Architecture

```text
┌──────────────────────────┐
│ loom CLI / SDK           │
└────────────┬─────────────┘
             │ REST / SSE
             v
┌──────────────────────────┐
│ Loom API                 │
│ auth · jobs · cache · SDK│
└──────┬─────────┬─────────┘
       │         │
       v         v
┌────────────┐ ┌──────────────────────┐
│ SQLite     │ │ Provider abstraction │
│ state      │ │ Gemini browser       │
└────────────┘ └──────────────────────┘
```

The CLI contains no browser automation, provider cookies, agent orchestration, or project database. It is only a transport and presentation client.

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

Use HTTPS or a private VPN for remote access. Browser cookies remain on the host.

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

## Security

- Host cookies are never included in CLI configuration.
- The CLI stores configuration and a current session pointer only.
- HTTP fetch and file tools are sandboxed and can be disabled.
- API keys and webhook secrets should be rotated independently.

## License

License not yet declared. Add a license before public distribution.
