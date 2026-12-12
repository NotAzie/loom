# Loom CLI

`loom` is a stateless remote client for the Loom Research Operating System. It does not start browser automation, hold project state, or execute research. The server host owns providers, cookies, sessions, memory, jobs, and project state.

Protocol: REST for commands and OpenAI-compatible Server-Sent Events (SSE) for streaming chat. Polling is used for research projects and jobs because it works across Termux, firewalls, NAT, mobile networks, and devices that cannot keep a WebSocket open.

## Install

Recommended package isolation:

```bash
python -m pip install --user pipx
pipx install loom-api
```

Without pipx:

```bash
python -m pip install --user loom-api
```

Termux:

```bash
pkg install python
python -m pip install --user loom-api
```

Windows:

```powershell
py -m pip install --user pipx
pipx install loom-api
```

Both executable names are available: `loom` controls the remote service and `loom-api` controls the host server.

## Configure

```bash
loom config set url https://loom.example.com
loom auth login
loom status
```

Environment variables take precedence:

```bash
LOOM_URL=https://loom.example.com
LOOM_API_KEY=loom_sk_...
LOOM_MODEL=gemini-auto
LOOM_TIMEOUT=300
LOOM_CONFIG_DIR=/secure/client/config
```

Configuration is stored at `$LOOM_CONFIG_DIR/config.json`, `$XDG_CONFIG_HOME/loom/config.json`, `$APPDATA/loom/config.json`, or `~/.config/loom/config.json`. API keys are stored with `0600` permissions where supported.

## Chat

Interactive:

```bash
loom chat
loom chat "Explain the trade-offs" --model gemini-pro
loom chat --no-stream "Return a brief answer"
```

Server-owned sessions:

```bash
loom session list
loom session use ses_...
loom chat --resume "Continue the investigation"
loom chat --new --title "Migration" "Start from this objective"
loom session show ses_...
loom session delete ses_...
```

The CLI stores only the current session ID locally. Project state, provider chat state, memory, and transcripts remain on the server.

Streaming requests include an idempotency key. If the device loses connectivity, retries replay server-cached SSE chunks rather than starting a duplicate turn. Project and job polling retry transient network failures independently.

## Research projects

```bash
loom project create "Design a fault-tolerant database migration" --budget '{"max_cycles":8,"max_nodes":24}'
loom project create "Investigate" --background
loom project watch research_...
loom project show research_...
loom project list
loom project cancel research_...
loom project run research_...
```

Use `--json` for script-friendly output:

```bash
loom --help
loom project list --json
loom job watch job_... --json
loom status --json
```

## Jobs and files

```bash
loom job list
loom job watch job_...
loom job cancel job_...
loom file upload report.pdf --purpose assistants
loom file download file_... ./report.pdf
loom file list
```

Downloads use HTTP Range requests and retain partial local files, allowing interrupted transfers to continue.

## Completion and updates

```bash
loom completion bash
loom completion zsh
loom completion fish
loom completion powershell
loom update --check
loom update
```

## Error handling

- HTTP 400 and 404 errors fail immediately with structured server messages.
- HTTP 408, 429, 5xx, DNS, timeout, and connection failures retry with exponential backoff.
- Exit 130 indicates cancellation.
- `--json` exposes machine-readable API payloads for automation.
- `LOOM_URL` must include the scheme and should use HTTPS outside a trusted LAN.
