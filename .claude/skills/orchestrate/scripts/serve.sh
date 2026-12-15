#!/usr/bin/env bash
# Run a ticket's API and web app from its worktree, on ports derived from the issue number,
# so several tickets can be tested side by side. Started by the built-in browser via launch.json.
# Usage: serve.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

[[ -d "$WT" ]] || { echo "no worktree at $WT" >&2; exit 1; }
read -r SERVE_WEB_PORT SERVE_API_PORT <<<"$(ports "$ISSUE")"

# The ticket's own stack (its database in the shared Postgres, its auth sidecar and bucket; see branch-stack.sh),
# with a demo tenant and login. Started on first use. Falls back to the main checkout's dev database if that fails.
if "$SKILL_DIR/scripts/branch-stack.sh" up "$ISSUE" --demo > "$STATE/serve-stack.log" 2>&1; then
  set -a; source "$STATE/stack.env"; set +a
  echo "issue #$ISSUE: private stack $BRANCH_STACK (demo login in $STATE/stack-demo.env)"
else
  echo "private stack failed (see $STATE/serve-stack.log); using the dev database" >&2
  # Worktrees have no .env (it is gitignored); use the main checkout's local settings.
  if [[ -f "$ROOT/.env" ]]; then set -a; source "$ROOT/.env"; set +a; fi
fi

cd "$WT"
uv run --project apps/api uvicorn erp_api.main:app --host 127.0.0.1 --port "$SERVE_API_PORT" &
api_pid=$!
trap 'kill "$api_pid" 2>/dev/null || true' EXIT INT TERM

echo "issue #$ISSUE: web http://127.0.0.1:$SERVE_WEB_PORT, API http://127.0.0.1:$SERVE_API_PORT (docs at /docs)"
VITE_API_URL="http://127.0.0.1:$SERVE_API_PORT" pnpm --filter @justerp/web exec vite --host 127.0.0.1 --port "$SERVE_WEB_PORT" --strictPort
