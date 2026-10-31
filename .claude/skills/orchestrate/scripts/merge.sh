#!/usr/bin/env bash
# Merge a ticket's PR once every check passed, then clean up and tick the ticket in its epic.
# Refuses to merge if any check failed, is still running, or no checks were reported.
# Usage: merge.sh <issue-number> [--local-green]
#   --local-green  only when GitHub Actions cannot start jobs (billing) and the user has allowed merging
#                  on local results: instead of CI, require that review.sh passed on exactly this branch
#                  head, with the current $BASE already merged into it (so nothing changed since).
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
LOCAL_GREEN="${2:-}"

gh_() { env -u GITHUB_TOKEN gh "$@"; }
repo="$(gh_ repo view --json nameWithOwner --jq .nameWithOwner)"
pr="$(gh_ pr list -R "$repo" --head "$BRANCH" --state open --json number --jq '.[0].number // empty')"
[[ -n "$pr" ]] || { echo "no open PR for $BRANCH" >&2; exit 1; }

if [[ "$LOCAL_GREEN" == "--local-green" ]]; then
  git -C "$WT" fetch --quiet origin "$BASE" "$BRANCH"
  head_sha="$(git -C "$WT" rev-parse HEAD)"
  [[ "$head_sha" == "$(git -C "$WT" rev-parse "origin/$BRANCH")" ]] || { echo "branch head is not pushed" >&2; exit 1; }
  [[ -z "$(git -C "$WT" status --porcelain)" ]] || { echo "worktree has uncommitted changes" >&2; exit 1; }
  [[ "$head_sha" == "$(cat "$STATE/reviewed-sha" 2>/dev/null)" ]] || { echo "review.sh has not passed on $head_sha; run it first" >&2; exit 1; }
  if ! git -C "$WT" merge-base --is-ancestor "origin/$BASE" HEAD; then
    # Harness-only commits (the orchestrate skill under .claude/) change no product code or tests, so a review
    # that passed before they landed still stands; anything else on master means: merge it and review again.
    moved="$(git -C "$WT" diff --name-only "HEAD...origin/$BASE" | grep -v '^\.claude/' || true)"
    [[ -z "$moved" ]] || { echo "$BASE moved since the review ($(wc -l <<<"$moved" | tr -d ' ') product file(s)); merge it and re-run review.sh" >&2; exit 1; }
    echo "local-green: $BASE moved only under .claude/ since the review; accepted"
  fi
  echo "local-green: review.sh passed on $head_sha with $BASE merged; skipping the CI gate"
else
read -r total failing pending <<<"$(gh_ pr view "$pr" -R "$repo" --json statusCheckRollup --jq '
  [.statusCheckRollup | length,
   ([.[] | select(.conclusion != null and .conclusion != "SUCCESS" and .conclusion != "SKIPPED" and .conclusion != "NEUTRAL")] | length),
   ([.[] | select(.status != null and .status != "COMPLETED")] | length)] | @tsv')"
if [[ "$total" == 0 || "$failing" != 0 || "$pending" != 0 ]]; then
  echo "PR #$pr not mergeable: $total checks, $failing failing, $pending pending" >&2
  exit 1
fi
fi

if ! gh_ pr merge "$pr" -R "$repo" --squash --delete-branch > /dev/null 2>&1; then
  echo "gh pr merge failed (GraphQL?); using the REST API" >&2
  gh_ api -X PUT "repos/$repo/pulls/$pr/merge" -f merge_method=squash --jq .merged > /dev/null
  gh_ api -X DELETE "repos/$repo/git/refs/heads/$BRANCH" > /dev/null 2>&1 || true
fi
[[ "$(gh_ pr view "$pr" -R "$repo" --json state --jq .state)" == "MERGED" ]] || { echo "merge of PR #$pr failed" >&2; exit 1; }
echo "merged PR #$pr for issue #$ISSUE"

"$(dirname "$0")/cleanup.sh" "$ISSUE"

# Tick the ticket in whichever epic lists it, but only when the merge closed the issue ("Part of #N" PRs leave it open).
[[ "$(gh_ issue view "$ISSUE" -R "$repo" --json state --jq .state)" == "CLOSED" ]] || { echo "issue #$ISSUE stays open: not ticked in its epic"; exit 0; }
for epic in $(gh_ issue list -R "$repo" --label epic --state all --limit 20 --json number --jq '.[].number'); do
  body="$(gh_ issue view "$epic" -R "$repo" --json body --jq .body)"
  if grep -q "^- \[ \] #$ISSUE\$" <<<"$body"; then
    sed "s/^- \[ \] #$ISSUE\$/- [x] #$ISSUE/" <<<"$body" | gh_ issue edit "$epic" -R "$repo" --body-file - > /dev/null
    echo "ticked #$ISSUE in epic #$epic"
  fi
done
echo "issue #$ISSUE: $(gh_ issue view "$ISSUE" -R "$repo" --json state --jq .state)"
