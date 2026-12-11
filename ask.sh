#!/usr/bin/env bash
# Phase 1 wrapper: ask.sh "<prompt>" -> timestamped log in logs/, exit code propagated.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROMPT="${1:?usage: ask.sh \"prompt\"}"
MODEL="${MODEL:-gemini-auto}"
TIMEOUT="${TIMEOUT:-90}"
TS="$(date +%Y%m%dT%H%M%S)"
LOG="$ROOT/logs/ask_${TS}_$$.log"

mkdir -p "$ROOT/logs" "$ROOT/state"

{
  echo "== started: $(date -Is)"
  echo "== model:   $MODEL"
  echo "== prompt:  $PROMPT"
  echo "== ----"
} >"$LOG"

cd "$ROOT"
"$ROOT/.venv/bin/python" "$ROOT/ask.py" "$PROMPT" --model "$MODEL" --timeout "$TIMEOUT" >>"$LOG" 2>&1
rc=$?

echo "== ----" >>"$LOG"
echo "== exit:    $rc" >>"$LOG"
cat "$LOG"
exit "$rc"
