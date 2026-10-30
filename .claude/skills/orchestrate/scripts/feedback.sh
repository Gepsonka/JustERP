#!/usr/bin/env bash
# Send review feedback (read from stdin) to the same pi agent session and run another round.
# Usage: feedback.sh <issue-number> <<'EOF' ... EOF   (run in the background)
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

[[ -f "$STATE/rounds" && -d "$WT" ]] || { echo "issue #$ISSUE has not been dispatched" >&2; exit 1; }
[[ "$(cat "$STATE/status")" != "running" ]] || { echo "issue #$ISSUE is still running" >&2; exit 1; }

round=$(( $(cat "$STATE/rounds") + 1 ))
feedback="$STATE/feedback-$round.md"
{
  echo "Review of your work on issue #$ISSUE found these problems. Address every numbered item, commit, rerun the checks, and reply with the same report shape as before."
  echo
  cat
} > "$feedback"
[[ "$(wc -l < "$feedback")" -gt 2 ]] || { echo "no feedback on stdin" >&2; rm -f "$feedback"; exit 2; }

run_pi "$feedback"
