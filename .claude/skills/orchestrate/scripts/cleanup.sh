#!/usr/bin/env bash
# Remove a ticket's worktree and local branch after its PR is merged (or the ticket is dropped),
# and archive its state and logs under .orchestrator/archive/.
# Usage: cleanup.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

[[ "$(cat "$STATE/status" 2>/dev/null)" != "running" ]] || { echo "issue #$ISSUE is still running" >&2; exit 1; }

# Stop the ticket's manual-test servers (serve.sh): a running Vite keeps writing into the worktree and makes
# `git worktree remove` fail with "Directory not empty".
read -r serve_web serve_api <<<"$(ports "$ISSUE")"
pkill -f -- "--port $serve_web --strictPort" 2>/dev/null || true
pkill -f -- "uvicorn erp_api.main:app --host 127.0.0.1 --port $serve_api" 2>/dev/null || true
sleep 1

# Free the ticket's private stack (its sidecar, database and bucket); best effort.
"$SKILL_DIR/scripts/branch-stack.sh" down "$ISSUE" > /dev/null 2>&1 || true

if [[ -d "$WT" ]]; then
  if [[ -n "$(git -C "$WT" status --porcelain)" ]]; then
    echo "worktree $WT has uncommitted changes; not removing it" >&2
    exit 1
  fi
  git -C "$ROOT" worktree remove "$WT"
fi
git -C "$ROOT" branch -D "$BRANCH" 2>/dev/null || true

if [[ -d "$STATE" ]]; then
  mkdir -p "$ROOT/.orchestrator/archive"
  mv "$STATE" "$ROOT/.orchestrator/archive/issue-$ISSUE-$(date +%Y%m%d-%H%M%S)"
fi
echo "cleaned up issue #$ISSUE"
