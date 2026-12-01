#!/usr/bin/env bash
# Push a ticket's branch and open its pull request (body from .orchestrator/issue-<n>/pr.md).
# Uses `gh pr create` (GraphQL) and falls back to the REST API when GraphQL fails.
# Usage: open-pr.sh <issue-number> "<title>"
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
title="${2:?usage: open-pr.sh <issue-number> \"<title>\"}"
body="$STATE/pr.md"
[[ -f "$body" ]] || { echo "write $body first" >&2; exit 1; }

gh_() { env -u GITHUB_TOKEN gh "$@"; }
repo="$(gh_ repo view --json nameWithOwner --jq .nameWithOwner 2>/dev/null || echo Gepsonka/JustERP)"

git -C "$WT" push -u origin "$BRANCH" 2>&1 | tail -1
if url="$(gh_ pr create -R "$repo" --base "$BASE" --head "$BRANCH" --title "$title" --body-file "$body" 2>/dev/null)"; then
  echo "$url"
else
  echo "gh pr create failed (GraphQL); using the REST API" >&2
  # --input avoids shell quoting of the body
  uv run --no-project --quiet python - "$title" "$BRANCH" "$BASE" "$body" > "$STATE/pr-request.json" <<'PY'
import json, sys
title, head, base, body_path = sys.argv[1:5]
print(json.dumps({"title": title, "head": head, "base": base, "body": open(body_path).read()}))
PY
  gh_ api "repos/$repo/pulls" --input "$STATE/pr-request.json" --jq .html_url
fi
