# Loom

Loom is a browser-backed AI API and autonomous Research Operating System.

It combines an OpenAI-compatible HTTP API, server-side Gemini browser sessions, persistent SQLite state, background jobs, resumable research projects, structured evidence, and a cross-platform CLI. The API/provider engine and browser credentials remain on the host. The `loom` CLI is a lightweight remote client.

## Highlights

- OpenAI-compatible chat, Responses, completions, embeddings, files, and SSE streaming
- Durable chat sessions and memory
- Gemini web provider with model discovery, media, citations, gems, search, and deep research
- Hierarchical persisted research projects with Executive and worker nodes
- Parent-approved expansion requests and independent verifier nodes
- Structured evidence ledger with verified, rejected, and uncertain states
- SQLite sessions, memory, cache, jobs, batches, usage, and project state
- Durable job queues and signed webhook retries
- Cross-platform `loom` CLI with interactive REPL, history, completion, JSON output, polling, and resumable file downloads

## Quickstart

### Host server

Install the project dependencies:

```bash
python -m pip install -e .
```

Start the server locally:

```bash
loom-api serve --host 127.0.0.1 --port 8765
```

For LAN or VPN access:

```bash
loom-api serve --host 0.0.0.0 --port 8765
```

Check provider readiness:

```bash
loom-api doctor
loom status
```

### Remote or local CLI

Configure the server and start the interactive shell:

```bash
loom config set url http://127.0.0.1:8765
loom
```

Inside Loom:

```text
loom › status
loom › chat Hello
loom › project list
loom › session list
loom › /help
loom › exit
```

One-shot commands:

```bash
loom status
loom chat "Explain the trade-offs"
loom project list
loom project create "Study database migration safety" --watch
loom session list
loom job list
loom file list
```

## Authentication

Authentication is optional by default. Enable it on the host:

```bash
LOOM_REQUIRE_AUTH=1 LOOM_API_KEYS=your-static-admin-key loom-api serve --host 0.0.0.0 --port 8765
```

Static keys and keys created through `/v1/keys` use Bearer authentication:

```bash
loom auth login --api-key loom_sk_...
```

API keys can also be supplied as an environment variable:

```bash
LOOM_API_KEY=loom_sk_... loom status
```

Use TLS or a trusted private tunnel outside an isolated LAN. Browser cookies remain server-side and must never be copied into the CLI.

## Research Operating System

Create a project:

```bash
loom project create "Research the options for migrating this database" \
  --budget '{"max_cycles":8,"max_nodes":24,"max_parallel":4,"min_confidence":0.85}' \
  --watch
```

Manage it through the CLI or API:

```bash
loom project list
loom project show research_...
loom project run research_...
loom project cancel research_...
```

```text
POST   /v1/research/projects
GET    /v1/research/projects
GET    /v1/research/projects/{id}
POST   /v1/research/projects/{id}/run
DELETE /v1/research/projects/{id}
```

Project state includes:

- Strategy and objective
- Executive and specialized worker nodes
- Parent/child hierarchy
- Expansion permissions
- Evidence claims and verifier results
- Confidence and unresolved uncertainties
- Synthesized decisions
- Progress and budget usage

## Chat and streaming

```bash
loom chat "Explain vector clocks"
loom chat --resume "Continue the investigation"
loom chat --no-stream "Return JSON only"
```

Direct API example:

```bash
curl http://127.0.0.1:8765/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

Streaming is SSE. Idempotency headers replay cached stream chunks instead of starting duplicate turns.

## Files

```bash
loom file upload report.pdf --purpose assistants
loom file list
loom file download file_... ./report.pdf
```

Uploads use multipart HTTP. Downloads retain partial files and retry interrupted Range transfers.

## Configuration

Environment variables:

| Variable | Purpose |
|---|---|
| `LOOM_URL` | CLI or SDK server URL |
| `LOOM_API_KEY` | Bearer API key |
| `LOOM_MODEL` | Default model |
| `LOOM_TIMEOUT` | CLI request timeout |
| `LOOM_CONFIG_DIR` | Local CLI config directory |
| `LOOM_REQUIRE_AUTH` | Require server authentication |
| `LOOM_API_KEYS` | Static server API keys |
| `LOOM_COOKIE_PATH` | Browser cookie jar |
| `LOOM_PROVIDER` | Provider implementation |
| `LOOM_MAX_CONCURRENT` | Provider concurrency |
| `LOOM_MAX_RESEARCH_PROJECTS` | Concurrent research projects |
| `LOOM_LOG_JSON` | JSON server logs |

CLI config is stored outside project state:

- Linux/WSL/Termux: `~/.config/loom/config.json`
- macOS: `~/.config/loom/config.json` unless `LOOM_CONFIG_DIR` or `XDG_CONFIG_HOME` is set
- Windows: `%APPDATA%/loom/config.json`

Set `LOOM_CONFIG_DIR` for deterministic behavior on Android Termux and portable setups.

## Scripting

```bash
loom --json status
loom --json project list
loom --quiet status
LOOM_COMPACT_OUTPUT=1 loom --json project list
NO_COLOR=1 loom status
```

Piped output is plain and non-animated. `NO_COLOR` disables terminal accents.

## Host deployment

For a single host:

```bash
loom-api serve --host 0.0.0.0 --port 8765
```

Production deployments should additionally:

- Enable authentication with `LOOM_REQUIRE_AUTH=1`.
- Place the API behind HTTPS using Caddy, nginx, Traefik, or a VPN.
- Restrict firewall access to trusted networks.
- Back up `LOOM_DATA_DIR/loom.sqlite3` and `LOOM_COOKIE_PATH` securely.
- Use a process supervisor and retain JSON logs.
- Keep the host process user separate from browser or shell credentials.
- Rotate API keys and cookie sessions independently.

Example key creation after authentication is enabled:

```bash
curl -X POST http://127.0.0.1:8765/v1/keys \
  -H 'Authorization: Bearer your-static-admin-key' \
  -H 'Content-Type: application/json' \
  -d '{"name":"terminal","scopes":["*"]}'
```

## Testing

```bash
python -m pytest -q
python -m compileall -q loom_api tests
```

## Operations

Initialize or migrate SQLite:

```bash
loom-api migrate
```

Create a consistent SQLite backup:

```bash
loom-api backup ./loom.sqlite3.backup
```

Health and metrics:

```bash
curl http://127.0.0.1:8765/health
curl http://127.0.0.1:8765/metrics
curl http://127.0.0.1:8765/v1/stats
```

## Security boundaries

- Browser cookies and provider sessions stay on the host.
- The CLI stores only configuration and the current session pointer locally.
- Project evidence, research nodes, memories, jobs, and batches stay in server SQLite.
- HTTP fetch and file tools are sandboxed and can be disabled by configuration.
- Outside a trusted LAN, put the API behind HTTPS and authentication.

## Package release checklist

Before publishing `loom-api`:

1. Replace the placeholder license section with an explicit license.
2. Tag a stable semantic version.
3. Run the complete test suite on Linux, macOS, and Windows.
4. Build wheel and source distributions.
5. Test `pipx install` and `pip install` in clean environments.
6. Verify `loom --help`, `loom status`, SSE streaming, file transfer, and project polling.
7. Publish release artifacts and checksums.

## Documentation

- [CLI guide](docs/CLI.md)
- [API guide](docs/API.md)
- [Research benchmark](docs/RESEARCH_BENCHMARK.md)

## License

Add a license file before publishing a package or repository for public distribution.
