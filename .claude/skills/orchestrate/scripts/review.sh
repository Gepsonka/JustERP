#!/usr/bin/env bash
# Run the review checks in a ticket's worktree and print a compact report.
# Usage: review.sh <issue-number> [--db]
#   --db  also reset the local Supabase database and run pgTAP (only when no other DB ticket is running)
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
DB="${2:-}"

[[ -d "$WT" ]] || { echo "no worktree at $WT" >&2; exit 1; }
cd "$WT"
git fetch --quiet origin "$BASE"

echo "== issue #$ISSUE, branch $BRANCH, round $(cat "$STATE/rounds" 2>/dev/null || echo '?')"
echo
echo "== commits"
git log --oneline "origin/$BASE..HEAD"
echo
echo "== diff stat"
git diff --stat "origin/$BASE...HEAD"
echo
echo "== uncommitted"
git status --short || true
echo

failed=0
check() {
  local name="$1"; shift
  local out
  if out="$("$@" 2>&1)"; then
    echo "PASS  $name"
  else
    echo "FAIL  $name"
    printf '%s\n' "$out" | tail -n 25 | sed 's/^/      /'
    failed=1
  fi
}

check "committed (clean worktree)" test -z "$(git status --porcelain)"
check "merges cleanly with $BASE" git merge-tree --write-tree HEAD "origin/$BASE"
check "pyproject files valid and lock current after merging $BASE" "$SKILL_DIR/scripts/check-merged-files.sh" "$BASE"
check "ruff" uv run --all-packages --all-groups ruff check .
check "ruff format" uv run --all-packages --all-groups ruff format --check packages apps tools modules
check "mypy" uv run --all-packages --all-groups mypy packages apps tools
check "pytest" uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests -q
check "typecheck" pnpm typecheck
check "unit tests" pnpm test:unit
check "theme up to date" pnpm --filter @justerp/ui build:theme --check
check "licenses" uv run --all-packages --all-groups python tools/license-check/check_licenses.py
if [[ "$DB" == "--db" ]]; then
  check "db reset" supabase db reset --local
  check "core module install" env DATABASE_URL="postgresql://postgres:postgres@127.0.0.1:54322/postgres" uv run --all-packages --all-groups erp modules install core
  check "pgTAP" supabase test db
fi

echo
if [[ "$failed" == 0 ]]; then echo "All checks passed. Now read the full diff: git -C $WT diff origin/$BASE...HEAD"; else echo "Some checks failed."; fi
exit "$failed"
