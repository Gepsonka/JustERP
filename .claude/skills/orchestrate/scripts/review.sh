#!/usr/bin/env bash
# Run the review checks in a ticket's worktree and print a compact report.
# Usage: review.sh <issue-number> [--db] [--e2e] [--docs]                     all selected checks in one run
#        review.sh <issue-number> --prepare                                    fetch, install dependencies, print commits and diff stat
#        review.sh <issue-number> --only static|tests|e2e [--db] [--docs]     one part of the review (see below)
#        review.sh <issue-number> --waive-e2e "<reason>"                       record the e2e part as waived (test/doc-only change)
#        review.sh <issue-number> --finalize                                   re-check whether every part passed for this commit
#   --db    also bring up the branch's own stack (database, sidecar, bucket) and run pgTAP against it
#   --e2e   also run every Playwright spec (on this issue's own port)
#   --docs  also build the Docusaurus site
# The Python tests always run in a private database built from the branch's migrations (see below).
#
# The review is split into three PARTS so that subagents can run the first two while the orchestrator runs the third
# (see SKILL.md, "Review by parts"):
#   static  committed, merges cleanly with master, lock/pyproject, ruff, ruff format, mypy, typecheck, theme, licenses, docs build
#   tests   private database, branch stack (--db), pytest (main and every module alone), unit tests, pgTAP (--db)
#   e2e     every Playwright spec (hermetic) on this ticket's own port
# `--only <part>` records the part's result for the current commit and master (state files part-<part>). Once all three
# parts match the current commit and master and the three reviewer verdicts (functionality, quality, tests; see review-verdict.sh) match the ticket's own change set (patch-id),
# reviewed-sha is written, which is what merge.sh --local-green checks. Without --only everything selected runs in one
# go and reviewed-sha is written directly (the verdicts are not required then).
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/instance.sh"
require_issue "${1:-}"
DB=""; E2E=""; DOCS=""; ONLY=""; PREPARE=""; WAIVE=""; FINALIZE=""
shift
while [[ $# -gt 0 ]]; do
  case "$1" in
    --db) DB="--db" ;;
    --e2e) E2E=1 ;;
    --docs) DOCS=1 ;;
    --prepare) PREPARE=1 ;;
    --finalize) FINALIZE=1 ;;
    --only)
      shift
      ONLY="${1:-}"
      [[ "$ONLY" =~ ^(static|tests|e2e)$ ]] || { echo "--only expects static, tests or e2e" >&2; exit 2; }
      ;;
    --waive-e2e)
      shift
      WAIVE="${1:-}"
      [[ -n "$WAIVE" ]] || { echo "--waive-e2e needs a reason" >&2; exit 2; }
      ;;
    *) echo "unknown flag $1" >&2; exit 2 ;;
  esac
  shift
done

[[ -d "$WT" ]] || { echo "no worktree at $WT" >&2; exit 1; }
cd "$WT"
git fetch --quiet origin "$BASE"

# --- recording of parts and verdicts -------------------------------------------------------------------------------
VERDICT_KINDS=(functionality quality tests)
head_sha() { git rev-parse HEAD; }
base_sha() { git rev-parse "origin/$BASE"; }

# A part counts only for the exact commit and master it ran on.
part_ok() {
  [[ "$(sed -n 1p "$STATE/part-$1" 2>/dev/null)" == "$(head_sha)" ]] || return 1
  local recorded
  recorded="$(sed -n 2p "$STATE/part-$1" 2>/dev/null)"
  [[ -n "$recorded" ]] || return 1
  [[ "$recorded" == "$(base_sha)" ]] && return 0
  # Harness-only commits on master (the orchestrate skill under .claude/) change no product code or tests, so a
  # part that ran before they landed still stands (same rule as merge.sh --local-green).
  git cat-file -e "$recorded^{commit}" 2>/dev/null || return 1
  [[ -z "$(git diff --name-only "$recorded" "origin/$BASE" | grep -v '^\.claude/' || true)" ]]
}
# The ticket's own change set, independent of where master is: `git diff origin/master...HEAD` is relative to the
# merge base, so merging a newer master into the branch (without touching the ticket's own lines) leaves its patch-id
# unchanged. A reviewer verdict is about that change set; the mechanical parts (static, tests, e2e) are the ones that
# must be rerun when master moves.
own_patch_id() { git diff "origin/$BASE...HEAD" | git patch-id --stable | cut -d' ' -f1; }
verdict_ok() {
  local line recorded result
  line="$(sed -n 1p "$STATE/verdict-$1" 2>/dev/null)"
  recorded="$(echo "$line" | cut -d' ' -f2)"
  result="$(echo "$line" | cut -d' ' -f3)"
  [[ "$result" == "PASS" && -n "$recorded" && "$recorded" == "$(own_patch_id)" ]]
}

finalize() {
  local missing=() part kind
  for part in static tests e2e; do part_ok "$part" || missing+=("part:$part"); done
  for kind in "${VERDICT_KINDS[@]}"; do verdict_ok "$kind" || missing+=("verdict:$kind"); done
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "not ready to merge for $(head_sha | cut -c1-8) on master $(base_sha | cut -c1-8): waiting for ${missing[*]}"
    return 1
  fi
  head_sha > "$STATE/reviewed-sha"
  base_sha > "$STATE/reviewed-base-sha"
  if grep -qx db "$STATE/part-tests" 2>/dev/null; then touch "$STATE/reviewed-db"; else rm -f "$STATE/reviewed-db"; fi
  echo "All parts and verdicts passed at $(head_sha | cut -c1-8) with $BASE $(base_sha | cut -c1-8): reviewed-sha recorded. Read nothing more; merge when the PR is open."
}

if [[ -n "$FINALIZE" ]]; then
  finalize
  exit $?
fi

if [[ -n "$WAIVE" ]]; then
  printf '%s\n%s\nwaived: %s\n' "$(head_sha)" "$(base_sha)" "$WAIVE" > "$STATE/part-e2e"
  echo "e2e part waived for $(head_sha | cut -c1-8): $WAIVE"
  finalize || true
  exit 0
fi

# Dependencies are installed once by --prepare (or the first full run); the parts of one review run side by side, and
# two concurrent installs into the same worktree race.
if [[ -z "$ONLY" || -n "$PREPARE" ]]; then
  # The branch may have merged master since its dependencies were installed.
  ( pnpm install --frozen-lockfile --prefer-offline && uv sync --all-packages --all-groups --quiet ) > /dev/null 2>&1 \
    || echo "warning: dependency install failed; results below may be stale"
fi

echo "== issue #$ISSUE, branch $BRANCH, round $(cat "$STATE/rounds" 2>/dev/null || echo '?'), head $(head_sha | cut -c1-8), $BASE $(base_sha | cut -c1-8)"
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
[[ -z "$PREPARE" ]] || exit 0

# Mirror the CI environment (.github/workflows/tests.yml): forced color changes CLI help output.
export FORCE_COLOR=1

want() { [[ -z "$ONLY" || "$ONLY" == "$1" ]]; }

# A private database per review, built like CI's in the shared instance (instance.sh): every migration of this
# branch from scratch with `erp db migrate`, then `erp modules install --all`. Other databases in the instance
# (the ticket's own, other reviews, the dev database) are never touched, so an agent running its own tests at the
# same moment cannot make the review fail.
REVIEW_DB="justerp_review_$ISSUE"
# `erp db migrate` creates the identity database `<db>_identity` next to it (#362): both go together.
drop_review_db() {
  container_running "$PG_CONTAINER" || return 0
  drop_database "$REVIEW_DB" > /dev/null 2>&1 || true
  drop_database "${REVIEW_DB}_identity" > /dev/null 2>&1 || true
}
setup_review_db() {
  # Runs in check's subshell: the lock (instance.sh) covers the instance start and the migration that may create
  # the cluster-wide roles, and is released however that ends.
  instance_lock || return 1
  local migrated=0
  ensure_pg_instance "$WT" && drop_database "$REVIEW_DB" > /dev/null \
    && drop_database "${REVIEW_DB}_identity" > /dev/null && create_database "$REVIEW_DB" \
    && uv run --all-packages --all-groups erp db migrate > /dev/null && migrated=1
  instance_unlock
  [[ "$migrated" == 1 ]] || return 1
  uv run --all-packages --all-groups erp modules install --all
}
# Exported here, not inside setup_review_db: `check` runs its command in a subshell.
export DATABASE_URL="$PG_ADMIN/$REVIEW_DB"
# Only the part that builds the database may drop it again (parts of one ticket run side by side).
if want tests; then trap drop_review_db EXIT; fi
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

if want static; then
  check "committed (clean worktree)" test -z "$(git status --porcelain)"
  check "merges cleanly with $BASE" git merge-tree --write-tree HEAD "origin/$BASE"
  check "pyproject files valid and lock current after merging $BASE" "$SKILL_DIR/scripts/check-merged-files.sh" "$BASE"
  check "ruff" uv run --all-packages --all-groups ruff check .
  check "ruff format" uv run --all-packages --all-groups ruff format --check packages apps tools modules
  check "mypy" uv run --all-packages --all-groups mypy packages apps tools
  # CI's module job also type-checks each module's own sources (tests.yml): do it for the modules this branch touches.
  for module_dir in $(git diff --name-only "origin/$BASE...HEAD" | grep '^modules/' | cut -d/ -f2 | sort -u); do
    [[ -d "modules/$module_dir/src" ]] && check "mypy (modules/$module_dir/src)" uv run --all-packages --all-groups mypy "modules/$module_dir/src"
  done
  check "typecheck" pnpm typecheck
  check "theme up to date" pnpm --filter @justerp/ui build:theme --check
  check "licenses" uv run --all-packages --all-groups python tools/license-check/check_licenses.py
  # A separate CI step (tests.yml): hard-coded UI strings, stale catalogs, unconverted-file allowlist.
  check "i18n catalogs and hard-coded strings" uv run --all-packages --all-groups erp i18n check
  if [[ -n "$DOCS" ]]; then
    check "docs build" pnpm --filter @justerp/docs build
  fi
fi

if want tests; then
  check "private database (all migrations from scratch + modules install)" setup_review_db
  if [[ "$DB" == "--db" ]]; then
    # The branch's own stack first: pytest then also runs the storage integration tests against the stack's own
    # bucket in the shared RustFS (S3_TEST_ENDPOINT). Never another project's S3 on this machine.
    check "branch stack up (migrations applied, modules installed, own bucket)" "$SKILL_DIR/scripts/branch-stack.sh" up "$ISSUE"
    if [[ -f "$STATE/stack.env" ]]; then
      while IFS='=' read -r key value; do
        case "$key" in S3_ENDPOINT_URL|S3_TEST_ENDPOINT|S3_BUCKET|S3_ACCESS_KEY|S3_SECRET_KEY|S3_REGION) export "$key=$value" ;; esac
      done < "$STATE/stack.env"
    fi
  fi
  check "pytest" uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests apps/worker/tests tools/erp-cli/tests tools/ci -q
  # Every module's own tests too, one run per module like CI (test file names repeat across modules, so a single
  # run cannot collect them): a module test broken by a core change must not slip through.
  for module_tests in $(ls -d modules/*/tests 2>/dev/null); do
    check "pytest ($module_tests)" uv run --all-packages --all-groups pytest "$module_tests" -q
  done
  check "unit tests" pnpm test:unit
  if [[ "$DB" == "--db" ]]; then
    # The branch's own database (see branch-stack.sh): its migrations are applied from scratch on the first start
    # and incrementally afterwards (recreated when an applied one changed), the modules are installed, and pgTAP
    # runs against it with `erp db test`. The dev database is never touched.
    check "pgTAP (branch stack)" "$SKILL_DIR/scripts/branch-stack.sh" test "$ISSUE"
  fi
fi

if want e2e && { [[ -n "$E2E" ]] || [[ "$ONLY" == "e2e" ]]; }; then
  # Its own port (the same one serve.sh uses), so it neither needs the dev server stopped nor collides with
  # an agent's e2e run on 5173.
  read -r E2E_PORT _ <<<"$(ports "$ISSUE")"
  # A dev server left over from the agent's own e2e run (or from serve.sh) in THIS ticket's worktree holds the
  # port and makes Playwright refuse to start; stop it. Anything running from another directory is left alone.
  for pid in $(lsof -nP -tiTCP:"$E2E_PORT" -sTCP:LISTEN 2>/dev/null); do
    if lsof -p "$pid" 2>/dev/null | awk '$4=="cwd"{print $9}' | grep -q "^$WT"; then kill "$pid" 2>/dev/null || true; sleep 1; fi
  done
  check "playwright (all specs)" bash -c "cd '$WT/apps/web' && CI=1 NO_COLOR=1 PLAYWRIGHT_PORT=$E2E_PORT pnpm exec playwright test --workers=\${ORCH_E2E_WORKERS:-3}"
  # The dev server regenerates the shared import map on start (issue #279) and can leave two tracked files modified,
  # which would fail the "committed" check of the next static run: put them back to the committed version.
  git checkout -- apps/web/index.html apps/web/src/shared/versions.ts 2>/dev/null || true
fi

echo
if [[ -n "$ONLY" ]]; then
  if [[ "$failed" == 0 ]]; then
    { head_sha; base_sha; [[ "$DB" == "--db" && "$ONLY" == "tests" ]] && echo db || true; } > "$STATE/part-$ONLY"
    echo "Part '$ONLY' passed at $(head_sha | cut -c1-8)."
    finalize || true
  else
    rm -f "$STATE/part-$ONLY" "$STATE/reviewed-sha" "$STATE/reviewed-base-sha" "$STATE/reviewed-db"
    echo "Part '$ONLY' FAILED."
  fi
  exit "$failed"
fi
if [[ "$failed" == 0 ]]; then
  # Recorded so merge.sh --local-green can tell that exactly this commit, on top of this master, passed.
  head_sha > "$STATE/reviewed-sha"
  base_sha > "$STATE/reviewed-base-sha"
  [[ "$DB" == "--db" ]] && touch "$STATE/reviewed-db" || rm -f "$STATE/reviewed-db"
  echo "All checks passed. Now read the full diff: git -C $WT diff origin/$BASE...HEAD"
else
  rm -f "$STATE/reviewed-sha" "$STATE/reviewed-base-sha" "$STATE/reviewed-db"
  echo "Some checks failed."
fi
exit "$failed"
