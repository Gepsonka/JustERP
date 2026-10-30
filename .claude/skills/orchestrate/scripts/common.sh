# Shared paths for the orchestrate scripts. Source this file; do not run it.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(git -C "$SKILL_DIR" rev-parse --show-toplevel)"
WORKTREES="${ORCH_WORKTREES:-$(dirname "$ROOT")/$(basename "$ROOT")-worktrees}"
BASE="${ORCH_BASE:-master}"
# Every agent run uses this model; change it here, not per run.
PI_MODEL="opencode-go/muse-spark-1.3-contributor"

require_issue() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] || { echo "usage: $(basename "$0") <issue-number>" >&2; exit 2; }
  ISSUE="$1"
  STATE="$ROOT/.orchestrator/issue-$ISSUE"
  WT="$WORKTREES/issue-$ISSUE"
  BRANCH="pi/issue-$ISSUE"
  SESSION_ID="issue-$ISSUE"
}

# Web and API ports for a ticket's manual-test servers: "<web> <api>".
ports() {
  echo "$((5200 + $1 % 700)) $((8100 + $1 % 700))"
}

# Run pi headless in the ticket's worktree with its fixed session, logging to the next round file.
run_pi() {
  local prompt_file="$1" round
  round=$(( $(cat "$STATE/rounds" 2>/dev/null || echo 0) + 1 ))
  echo "$round" > "$STATE/rounds"
  local log="$STATE/round-$round.log"
  local args=(-p --approve --model "$PI_MODEL" --session-dir "$STATE/session" --session-id "$SESSION_ID"
    --name "$SESSION_ID" --append-system-prompt "$SKILL_DIR/agent-brief.md")
  if [[ -n "${ORCH_THINKING:-}" ]]; then args+=(--thinking "$ORCH_THINKING"); fi

  echo "running" > "$STATE/status"
  echo "issue #$ISSUE round $round: pi running in $WT (log: $log)"
  local code=0
  ( cd "$WT" && pi "${args[@]}" "$(cat "$prompt_file")" ) > "$log" 2>&1 || code=$?
  echo "$code" > "$STATE/exit-code"
  if [[ "$code" == 0 ]]; then echo "needs-review" > "$STATE/status"; else echo "failed" > "$STATE/status"; fi
  echo "issue #$ISSUE round $round finished with exit code $code"
  echo "----- last 60 lines of $log -----"
  tail -n 60 "$log"
  return "$code"
}
