#!/usr/bin/env bash
# Run the three mechanical review parts in order (static with docs, tests with the database, e2e) and log them to
# .orchestrator/issue-<n>/chain.log, ending with CHAIN-DONE. Read the whole log: a part can fail before CHAIN-DONE.
# Usage: chain.sh <issue-number>   (run in the background)
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
set +e  # common.sh sets -e: a failing part must not stop the chain
[[ -f ~/.config/justerp/harness-env.sh ]] && source ~/.config/justerp/harness-env.sh
R="$SKILL_DIR/scripts/review.sh"; L="$STATE/chain.log"
: > "$L"
for part in "static --docs" "tests --db" "e2e"; do
  echo "=== ${part%% *}" >> "$L"
  # shellcheck disable=SC2086
  bash "$R" "$ISSUE" --only $part >> "$L" 2>&1
  echo "exit $?" >> "$L"
done
echo CHAIN-DONE >> "$L"
