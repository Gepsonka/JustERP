#!/usr/bin/env bash
# Record a reviewer's verdict for the ticket's CURRENT commit. Used by the review subagents (see SKILL.md, "Review by
# parts"); the verdict only counts for the commit it was written on, so a new push by the ticket's agent voids it.
# Usage: review-verdict.sh <issue-number> functionality|quality|tests PASS|FAIL ["one-line summary"]
# When every part and verdict matches the current commit, review.sh's finalize step writes reviewed-sha.
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
kind="${2:-}"; result="${3:-}"; note="${4:-}"
[[ "$kind" =~ ^(functionality|quality|tests)$ ]] || { echo "kind must be functionality, quality or tests" >&2; exit 2; }
[[ "$result" =~ ^(PASS|FAIL)$ ]] || { echo "result must be PASS or FAIL" >&2; exit 2; }
sha="$(git -C "$WT" rev-parse HEAD)"
# Bound to the ticket's own change set (patch-id of `git diff origin/master...HEAD`), so merging a newer master into
# the branch does not void the verdict; any change to the ticket's own diff does.
patch="$(git -C "$WT" diff "origin/$BASE...HEAD" | git patch-id --stable | cut -d' ' -f1)"
{ echo "$sha $patch $result"; [[ -z "$note" ]] || echo "$note"; } > "$STATE/verdict-$kind"
echo "verdict $kind $result recorded for $(echo "$sha" | cut -c1-8) (change set ${patch:0:8})"
"$SKILL_DIR/scripts/review.sh" "$ISSUE" --finalize || true
