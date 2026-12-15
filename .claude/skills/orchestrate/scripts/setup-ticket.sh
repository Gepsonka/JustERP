#!/usr/bin/env bash
# Prepare a ticket for a Claude subagent implementer: worktree, dependencies and (unless ORCH_STACK=0) the
# branch's private stack. It does not start an agent: the orchestrator spawns a Claude subagent with the Agent
# tool afterwards, pointing it at agent-brief.md and .orchestrator/issue-<n>/notes.md.
# Usage: setup-ticket.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
mkdir -p "$STATE"
echo 1 > "$STATE/rounds"; echo running > "$STATE/status"; echo claude > "$STATE/implementer"
git -C "$ROOT" fetch --quiet origin "$BASE"
[[ -d "$WT" ]] || git -C "$ROOT" worktree add --quiet -b "$BRANCH" "$WT" "origin/$BASE"
{
  ( cd "$WT" && { pnpm install --offline --frozen-lockfile || pnpm install --frozen-lockfile; } )
  ( cd "$WT" && uv sync --all-packages --all-groups --quiet )
} > "$STATE/setup.log" 2>&1 || { echo "dependency setup failed, see $STATE/setup.log" >&2; exit 1; }
if [[ "${ORCH_STACK:-1}" == 1 ]]; then
  if "$SKILL_DIR/scripts/branch-stack.sh" up "$ISSUE" > "$STATE/stack-up.log" 2>&1; then echo "stack up"; else echo "stack FAILED, see $STATE/stack-up.log" >&2; fi
fi
echo "ready: worktree $WT, state $STATE"
