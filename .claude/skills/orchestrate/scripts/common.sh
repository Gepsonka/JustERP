# Shared paths for the orchestrate scripts. Source this file; do not run it.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(git -C "$SKILL_DIR" rev-parse --show-toplevel)"
WORKTREES="${ORCH_WORKTREES:-$(dirname "$ROOT")/$(basename "$ROOT")-worktrees}"
BASE="${ORCH_BASE:-master}"
# Every agent run uses this model; change it here, not per run.
PI_MODEL="opencode-go/muse-spark-1.3-contributor"
MAX_NUDGES="${ORCH_MAX_NUDGES:-2}"
NUDGE="Your last message ended your turn without finishing the ticket. If it contained a tool call written as text, that call was NOT executed: make it again as a real tool call. Continue the work until the ticket is done and committed, then reply with the final report in the required shape."

require_issue() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] || { echo "usage: $(basename "$0") <issue-number>" >&2; exit 2; }
  ISSUE="$1"
  STATE="$ROOT/.orchestrator/issue-$ISSUE"
  WT="$WORKTREES/issue-$ISSUE"
  BRANCH="pi/issue-$ISSUE"
  # The active pi session; replaced by a fresh one if the provider refuses to resume it.
  SESSION_ID="$(cat "$STATE/session-id" 2>/dev/null || echo "issue-$ISSUE")"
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
  local args
  pi_args() {
    args=(-p --approve --model "$PI_MODEL" --session-dir "$STATE/session" --session-id "$SESSION_ID"
      --name "$SESSION_ID" --append-system-prompt "$SKILL_DIR/agent-brief.md"
      --no-autoformat=true)  # pi-lens would otherwise reformat files after the agent's last commit.
    # Extension flags take a value; the space form would swallow the prompt, hence `=true` and `--`.
    if [[ -n "${ORCH_THINKING:-}" ]]; then args+=(--thinking "$ORCH_THINKING"); fi
  }
  pi_args

  echo "running" > "$STATE/status"
  echo "issue #$ISSUE round $round: pi running in $WT (log: $log)"
  local code=0 nudges=0
  ( cd "$WT" && pi "${args[@]}" -- "$(cat "$prompt_file")" ) > "$log" 2>&1 || code=$?
  # The provider can refuse to replay a long session (HTTP 400). Start a fresh session that
  # picks up from the worktree, with the original brief and this round's request.
  if [[ "$code" != 0 && "$round" -gt 1 ]] && grep -q "API error (400)" "$log"; then
    SESSION_ID="issue-$ISSUE-s$round"
    echo "$SESSION_ID" > "$STATE/session-id"
    pi_args
    local fresh="$STATE/resume-$round.md"
    {
      cat "$STATE/brief.md"
      echo
      echo "--- Continuing earlier work ---"
      echo "An earlier agent session on this ticket can no longer be resumed. Its work is in this worktree:"
      echo "start with \`git log --oneline origin/$BASE..HEAD\`, \`git status\` and \`git diff\`, then continue from there."
      echo
      echo "--- Current request ---"
      cat "$prompt_file"
    } > "$fresh"
    echo "issue #$ISSUE round $round: session could not be resumed, starting fresh session $SESSION_ID"
    echo "----- fresh session $SESSION_ID -----" >> "$log"
    code=0
    ( cd "$WT" && pi "${args[@]}" -- "$(cat "$fresh")" ) >> "$log" 2>&1 || code=$?
  fi
  # Some models end a turn by writing a tool call as text, or stop before the report. Nudge the
  # same session to carry on, at most MAX_NUDGES times, until the final report appears.
  while [[ "$code" == 0 && "$nudges" -lt "$MAX_NUDGES" ]] && ! grep -q "^## Acceptance criteria" "$log"; do
    nudges=$((nudges + 1))
    echo "issue #$ISSUE round $round: no final report yet, nudging the agent ($nudges/$MAX_NUDGES)"
    echo "----- nudge $nudges -----" >> "$log"
    ( cd "$WT" && pi "${args[@]}" -- "$NUDGE" ) >> "$log" 2>&1 || code=$?
  done
  echo "$code" > "$STATE/exit-code"
  if [[ "$code" == 0 ]]; then echo "needs-review" > "$STATE/status"; else echo "failed" > "$STATE/status"; fi
  echo "issue #$ISSUE round $round finished with exit code $code"
  echo "----- last 60 lines of $log -----"
  tail -n 60 "$log"
  return "$code"
}
