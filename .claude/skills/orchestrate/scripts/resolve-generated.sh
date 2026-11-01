#!/usr/bin/env bash
# After `git merge origin/master` left conflicts in the GENERATED API artifacts (the OpenAPI snapshots, kernel and
# per-module, and the generated API reference pages), take master's copy and regenerate them from the branch's code.
# The hand-written changelogs (`CHANGELOG.md`) and `ui_allowlist.json` are NOT generated: a conflict there stays and
# is reported for a manual merge. Leaves the merge uncommitted when other conflicts remain; otherwise stages
# everything and tells you to commit.
# Usage: resolve-generated.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
cd "$WT"
generated_dirs=(apps/api/openapi apps/docs/public/api-reference)
is_generated() { case "$1" in *CHANGELOG.md | */ui_allowlist.json) return 1 ;; *) return 0 ;; esac; }
while IFS= read -r f; do
  if is_generated "$f"; then git checkout --theirs -- "$f"; fi
done < <(git ls-files -u -- "${generated_dirs[@]}" | cut -f2 | sort -u)
uv sync --all-packages --all-groups --quiet
uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py | tail -1
uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py | tail -1
# Stage every generated file that changed or is new; refuse one that still holds conflict markers.
while IFS= read -r f; do
  is_generated "$f" || continue
  grep -q '^<<<<<<<' "$f" && { echo "conflict markers left in $f" >&2; exit 1; }
  git add -- "$f"
done < <(git ls-files -m -o --exclude-standard -- "${generated_dirs[@]}" | sort -u)
remaining="$(git diff --name-only --diff-filter=U)"
if [[ -n "$remaining" ]]; then echo "other conflicts remain:"; echo "$remaining"; exit 1; fi
echo "generated files resolved and regenerated; commit the merge"
