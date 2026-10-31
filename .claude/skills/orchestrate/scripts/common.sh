# Shared paths for the orchestrate scripts. Source this file; do not run it.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="$(git -C "$SKILL_DIR" rev-parse --show-toplevel)"
WORKTREES="${ORCH_WORKTREES:-$(dirname "$ROOT")/$(basename "$ROOT")-worktrees}"
BASE="${ORCH_BASE:-master}"
# Every agent run uses this model; change it here, not per run.
PI_MODEL="opencode-go/muse-spark-1.3-contributor"
MAX_NUDGES="${ORCH_MAX_NUDGES:-2}"
# A run whose session and log stop growing for this long is considered hung and is killed.
STALL_SECONDS="${ORCH_STALL_SECONDS:-1200}"
# A run that has printed its final report and then goes silent this long is finished (pi may not exit).
REPORT_GRACE_SECONDS="${ORCH_REPORT_GRACE_SECONDS:-180}"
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
      --no-skills       # the skills catalogue is ~40 KB of the system prompt; the repo's own skills/ files are read on demand.
      --no-extensions)  # pi extensions (pi-lens, subagents, ...) add ~110 KB of tool definitions to EVERY request, which
                        # made agents hit the provider's request limit within a minute (HTTP 400); built-in tools suffice.
                        # (This also removes pi-lens' autoformat, so its --no-autoformat flag must not be passed.)
    # Extension flags take a value; the space form would swallow the prompt, hence `=true` and `--`.
    if [[ -n "${ORCH_THINKING:-}" ]]; then args+=(--thinking "$ORCH_THINKING"); fi
  }
  pi_args

  # Run pi with one prompt, appending to the round log. Kill it (exit 124) if neither its session
  # nor the log grows for STALL_SECONDS: a provider hiccup can leave pi waiting forever.
  run_watched() {
    ( cd "$WT" && exec pi "${args[@]}" -- "$1" ) >> "$log" 2>&1 &
    local pid=$! last size cur
    last=$(date +%s)
    size=-1
    while kill -0 "$pid" 2>/dev/null; do
      sleep 20
      cur=$( { cat "$STATE"/session/*.jsonl 2>/dev/null; cat "$log"; } | wc -c | tr -d ' ')
      if [[ "$cur" != "$size" ]]; then size=$cur; last=$(date +%s); fi
      # pi can finish its report and then never exit. Waiting out the stall limit would make the caller
      # start a second full attempt on a finished ticket, so a present report plus a short silence is "done".
      if (( $(date +%s) - last > REPORT_GRACE_SECONDS )) && grep -q "^## Acceptance criteria" "$log"; then
        echo "----- final report present and no activity for ${REPORT_GRACE_SECONDS}s, stopping pi -----" >> "$log"
        kill "$pid" 2>/dev/null; sleep 5; kill -9 "$pid" 2>/dev/null
        wait "$pid" 2>/dev/null
        return 0
      fi
      if (( $(date +%s) - last > STALL_SECONDS )); then
        echo "----- no progress for ${STALL_SECONDS}s, killing pi -----" >> "$log"
        kill "$pid" 2>/dev/null; sleep 5; kill -9 "$pid" 2>/dev/null
        wait "$pid" 2>/dev/null
        return 124
      fi
    done
    wait "$pid"
  }

  # Start a fresh session that picks up from the worktree, with the brief and this round's request.
  start_fresh() {
    SESSION_ID="issue-$ISSUE-s$round-$1"
    echo "$SESSION_ID" > "$STATE/session-id"
    pi_args
    local fresh="$STATE/resume-$round-$1.md"
    if [[ "$prompt_file" == "$STATE/brief.md" ]]; then
      cp "$prompt_file" "$fresh"
    else
    {
      cat "$STATE/brief.md"
      echo
      echo "--- Continuing earlier work ---"
      echo "An earlier agent session on this ticket cannot be continued. Any work it did is in this worktree:"
      echo "start with \`git log --oneline origin/$BASE..HEAD\`, \`git status\` and \`git diff\`, then continue from there."
      echo
      echo "--- Current request ---"
      cat "$prompt_file"
    } > "$fresh"
    fi
    echo "issue #$ISSUE round $round: starting fresh session $SESSION_ID ($1)"
    echo "----- fresh session $SESSION_ID ($1) -----" >> "$log"
    code=0
    run_watched "$(cat "$fresh")" || code=$?
  }

  echo "running" > "$STATE/status"
  echo "issue #$ISSUE round $round: pi running in $WT (log: $log)"
  local code=0 nudges=0
  : > "$log"
  run_watched "$(cat "$prompt_file")" || code=$?
  # A hung run is retried once in a fresh session.
  if [[ "$code" == 124 ]]; then start_fresh stalled; fi
  # The provider can refuse to replay a long session (HTTP 400).
  # Any provider API error (a refused replay of a long session, or a transient 4xx/5xx) is retried
  # once in a fresh session after a short pause.
  if [[ "$code" != 0 ]] && grep -q "API error" "$log"; then sleep 20; start_fresh api-error; fi
  # Some models end a turn by writing a tool call as text, or stop before the report. Nudge the
  # same session to carry on, at most MAX_NUDGES times, until the final report appears.
  while [[ "$code" == 0 && "$nudges" -lt "$MAX_NUDGES" ]] && ! grep -q "^## Acceptance criteria" "$log"; do
    nudges=$((nudges + 1))
    echo "issue #$ISSUE round $round: no final report yet, nudging the agent ($nudges/$MAX_NUDGES)"
    echo "----- nudge $nudges -----" >> "$log"
    run_watched "$NUDGE" || code=$?
  done
  echo "$code" > "$STATE/exit-code"
  if [[ "$code" == 0 ]]; then echo "needs-review" > "$STATE/status"; else echo "failed" > "$STATE/status"; fi
  echo "issue #$ISSUE round $round finished with exit code $code"
  echo "----- last 60 lines of $log -----"
  tail -n 60 "$log"
  return "$code"
}
