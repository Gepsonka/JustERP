#!/usr/bin/env bash
# Run the review checks in a ticket's worktree and print a compact report.
# Usage: review.sh <issue-number> [--db] [--e2e] [--docs]
#   --db    also apply the branch's migrations to the shared database and run pgTAP there
#   --e2e   also run every Playwright spec (needs port 5173 free: stop the dev web server first)
#   --docs  also build the Docusaurus site
# The Python tests always run in a private database built from the branch's migrations (see below).
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
DB=""; E2E=""; DOCS=""
for flag in "${@:2}"; do
  case "$flag" in
    --db) DB="--db" ;;
    --e2e) E2E=1 ;;
    --docs) DOCS=1 ;;
    *) echo "unknown flag $flag" >&2; exit 2 ;;
  esac
done

[[ -d "$WT" ]] || { echo "no worktree at $WT" >&2; exit 1; }
cd "$WT"
git fetch --quiet origin "$BASE"

# The branch may have merged master since its dependencies were installed.
( pnpm install --frozen-lockfile --prefer-offline && uv sync --all-packages --all-groups --quiet ) > /dev/null 2>&1 \
  || echo "warning: dependency install failed; results below may be stale"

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

# Mirror the CI environment (.github/workflows/tests.yml): forced color changes CLI help output.
export FORCE_COLOR=1

# A private database per review, built like CI's: shim for the supabase-managed schemas, every
# migration of this branch in order, then `erp modules install --all`. The shared dev database is
# used by every agent at once, and its fixed-name scratch tables (t99.widget) and unmerged
# migrations made reviews fail whenever an agent ran its own tests at the same moment.
DB_BASE="${ORCH_DB_BASE:-postgresql://postgres:postgres@127.0.0.1:54322}"
REVIEW_DB="erp_review_$ISSUE"
drop_review_db() { psql "$DB_BASE/postgres" -q -c "drop database if exists $REVIEW_DB with (force)" > /dev/null 2>&1 || true; }
trap drop_review_db EXIT
setup_review_db() {
  drop_review_db
  psql "$DB_BASE/postgres" -q -v ON_ERROR_STOP=1 -c "create database $REVIEW_DB" || return 1
  psql "$DB_BASE/$REVIEW_DB" -q -v ON_ERROR_STOP=1 -f "$SKILL_DIR/scripts/review-db-shim.sql" || return 1
  local f
  for f in supabase/migrations/*.sql; do
    psql "$DB_BASE/$REVIEW_DB" -q -v ON_ERROR_STOP=1 -f "$f" > /dev/null || { echo "migration $f failed"; return 1; }
  done
  uv run --all-packages --all-groups erp modules install --all
}
# Exported here, not inside setup_review_db: `check` runs its command in a subshell.
REVIEW_HOST="${DB_BASE#postgresql://postgres:postgres@}"
export DATABASE_URL="$DB_BASE/$REVIEW_DB"
export ENGINE_DATABASE_URL="postgresql://erp_engine:postgres@$REVIEW_HOST/$REVIEW_DB"
export WORKER_DATABASE_URL="postgresql://erp_worker:postgres@$REVIEW_HOST/$REVIEW_DB"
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
check "private database (all migrations from scratch + modules install)" setup_review_db
check "pytest" uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests apps/worker/tests tools/erp-cli/tests tools/ci -q
check "typecheck" pnpm typecheck
check "unit tests" pnpm test:unit
check "theme up to date" pnpm --filter @justerp/ui build:theme --check
check "licenses" uv run --all-packages --all-groups python tools/license-check/check_licenses.py
if [[ -n "$DOCS" ]]; then
  check "docs build" pnpm --filter @justerp/docs build
fi
if [[ -n "$E2E" ]]; then
  check "playwright (all specs)" bash -c "cd '$WT/apps/web' && CI=1 NO_COLOR=1 pnpm exec playwright test"
fi
if [[ "$DB" == "--db" ]]; then
  # Never reset the shared local database: other agents work in it. CI's database job applies every
  # migration to a fresh database on each PR, so a from-scratch run is covered there.
  check "this branch's migrations are applied" bash -c "cd '$WT' && '$SKILL_DIR/scripts/check-migrations.sh'"
  check "core module install (shared database)" env DATABASE_URL="$DB_BASE/postgres" ENGINE_DATABASE_URL="postgresql://erp_engine:postgres@$REVIEW_HOST/postgres" WORKER_DATABASE_URL="postgresql://erp_worker:postgres@$REVIEW_HOST/postgres" uv run --all-packages --all-groups erp modules install core
  check "pgTAP" supabase test db
fi

echo
if [[ "$failed" == 0 ]]; then
  # Recorded so merge.sh --local-green can tell that exactly this commit, on top of this master, passed.
  git rev-parse HEAD > "$STATE/reviewed-sha"
  git rev-parse "origin/$BASE" > "$STATE/reviewed-base-sha"
  [[ "$DB" == "--db" ]] && touch "$STATE/reviewed-db" || rm -f "$STATE/reviewed-db"
  echo "All checks passed. Now read the full diff: git -C $WT diff origin/$BASE...HEAD"
else
  rm -f "$STATE/reviewed-sha" "$STATE/reviewed-base-sha" "$STATE/reviewed-db"
  echo "Some checks failed."
fi
exit "$failed"
