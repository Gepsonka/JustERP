#!/usr/bin/env bash
# Run a ticket's API and web app from its worktree, on ports derived from the issue number,
# so several tickets can be tested side by side. Started by the built-in browser via launch.json.
# Usage: serve.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

[[ -d "$WT" ]] || { echo "no worktree at $WT" >&2; exit 1; }
read -r SERVE_WEB_PORT SERVE_API_PORT <<<"$(ports "$ISSUE")"

# Worktrees have no .env (it is gitignored); use the main checkout's local settings.
if [[ -f "$ROOT/.env" ]]; then set -a; source "$ROOT/.env"; set +a; fi

cd "$WT"
uv run --project apps/api uvicorn erp_api.main:app --host 127.0.0.1 --port "$SERVE_API_PORT" &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true' EXIT INT TERM

echo "issue #$ISSUE: web http://127.0.0.1:$SERVE_WEB_PORT, API http://127.0.0.1:$SERVE_API_PORT (docs at /docs)"
VITE_API_URL="http://127.0.0.1:$SERVE_API_PORT" pnpm --filter @justerp/web exec vite --host 127.0.0.1 --port "$SERVE_WEB_PORT" --strictPort
