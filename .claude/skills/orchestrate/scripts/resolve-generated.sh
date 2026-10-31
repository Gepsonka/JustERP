#!/usr/bin/env bash
# After `git merge origin/master` left conflicts in the GENERATED API artifacts (the OpenAPI snapshot and the
# generated API reference pages), take master's copy and regenerate them from the branch's code. Leaves the merge
# uncommitted when other conflicts remain; otherwise stages everything and tells you to commit.
# Usage: resolve-generated.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
cd "$WT"
generated=(apps/api/openapi/openapi.v1.json apps/docs/public/api-reference/index.md apps/docs/public/api-reference/paths.md apps/docs/public/api-reference/schemas.md)
for f in "${generated[@]}"; do
  if git ls-files -u -- "$f" | grep -q .; then git checkout --theirs -- "$f"; fi
done
uv sync --all-packages --all-groups --quiet
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py | tail -1
uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py | tail -1
for f in "${generated[@]}"; do
  grep -q '^<<<<<<<' "$f" && { echo "conflict markers left in $f" >&2; exit 1; }
  git add -- "$f"
done
remaining="$(git diff --name-only --diff-filter=U)"
if [[ -n "$remaining" ]]; then echo "other conflicts remain:"; echo "$remaining"; exit 1; fi
echo "generated files resolved and regenerated; commit the merge"
