#!/usr/bin/env bash
# Wait for the latest CI run on a ticket's branch to finish, then print every job's result.
# Exits 0 only if the run succeeded. Run it in the background; it returns when CI is done.
# Usage: watch-ci.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

gh_() { env -u GITHUB_TOKEN gh "$@"; }
repo="$(gh_ repo view --json nameWithOwner --jq .nameWithOwner)"
head="$(git -C "$WT" rev-parse HEAD)"

pr_state="$(gh_ pr list -R "$repo" --head "$BRANCH" --state open --json number,mergeable --jq '.[0] | "\(.number) \(.mergeable)"')"
for _ in $(seq 1 6); do
  [[ "$pr_state" == *UNKNOWN* ]] || break
  sleep 5
  pr_state="$(gh_ pr list -R "$repo" --head "$BRANCH" --state open --json number,mergeable --jq '.[0] | "\(.number) \(.mergeable)"')"
done
if [[ "$pr_state" == *CONFLICTING* ]]; then
  echo "PR #${pr_state%% *} for $BRANCH conflicts with $BASE; CI will not run until the conflicts are resolved" >&2
  exit 2
fi

run=""
for _ in $(seq 1 40); do
  run="$(gh_ run list -R "$repo" --branch "$BRANCH" --commit "$head" --workflow CI --limit 1 --json databaseId --jq '.[0].databaseId // empty')"
  [[ -n "$run" ]] && break
  sleep 5
done
[[ -n "$run" ]] || { echo "no CI run found for $BRANCH at $head" >&2; exit 1; }

echo "watching CI run $run for issue #$ISSUE ($BRANCH @ ${head:0:7})"
code=0
gh_ run watch "$run" -R "$repo" --exit-status --interval 30 > /dev/null 2>&1 || code=$?
gh_ run view "$run" -R "$repo" --json conclusion,jobs --jq '"run: \(.conclusion)", (.jobs[] | "\(.name): \(.conclusion)")'
exit "$code"
