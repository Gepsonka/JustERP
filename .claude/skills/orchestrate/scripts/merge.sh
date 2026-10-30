#!/usr/bin/env bash
# Merge a ticket's PR once every check passed, then clean up and tick the ticket in its epic.
# Refuses to merge if any check failed, is still running, or no checks were reported.
# Usage: merge.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

gh_() { env -u GITHUB_TOKEN gh "$@"; }
repo="$(gh_ repo view --json nameWithOwner --jq .nameWithOwner)"
pr="$(gh_ pr list -R "$repo" --head "$BRANCH" --state open --json number --jq '.[0].number // empty')"
[[ -n "$pr" ]] || { echo "no open PR for $BRANCH" >&2; exit 1; }

read -r total failing pending <<<"$(gh_ pr view "$pr" -R "$repo" --json statusCheckRollup --jq '
  [.statusCheckRollup | length,
   ([.[] | select(.conclusion != null and .conclusion != "SUCCESS" and .conclusion != "SKIPPED" and .conclusion != "NEUTRAL")] | length),
   ([.[] | select(.status != null and .status != "COMPLETED")] | length)] | @tsv')"
if [[ "$total" == 0 || "$failing" != 0 || "$pending" != 0 ]]; then
  echo "PR #$pr not mergeable: $total checks, $failing failing, $pending pending" >&2
  exit 1
fi

if ! gh_ pr merge "$pr" -R "$repo" --squash --delete-branch > /dev/null 2>&1; then
  echo "gh pr merge failed (GraphQL?); using the REST API" >&2
  gh_ api -X PUT "repos/$repo/pulls/$pr/merge" -f merge_method=squash --jq .merged > /dev/null
  gh_ api -X DELETE "repos/$repo/git/refs/heads/$BRANCH" > /dev/null 2>&1 || true
fi
[[ "$(gh_ pr view "$pr" -R "$repo" --json state --jq .state)" == "MERGED" ]] || { echo "merge of PR #$pr failed" >&2; exit 1; }
echo "merged PR #$pr for issue #$ISSUE"

"$(dirname "$0")/cleanup.sh" "$ISSUE"

# Tick the ticket in whichever epic lists it.
for epic in $(gh_ issue list -R "$repo" --label epic --state all --limit 20 --json number --jq '.[].number'); do
  body="$(gh_ issue view "$epic" -R "$repo" --json body --jq .body)"
  if grep -q "^- \[ \] #$ISSUE\$" <<<"$body"; then
    sed "s/^- \[ \] #$ISSUE\$/- [x] #$ISSUE/" <<<"$body" | gh_ issue edit "$epic" -R "$repo" --body-file - > /dev/null
    echo "ticked #$ISSUE in epic #$epic"
  fi
done
echo "issue #$ISSUE: $(gh_ issue view "$ISSUE" -R "$repo" --json state --jq .state)"
