#!/usr/bin/env bash
# Create a worktree for a GitHub issue and run a headless pi agent on it.
# Usage: dispatch.sh <issue-number>   (run in the background; it returns when the agent finishes)
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"

if [[ -f "$STATE/rounds" ]]; then
  echo "issue #$ISSUE was already dispatched (state in $STATE). Use feedback.sh to continue, or cleanup.sh first." >&2
  exit 1
fi
mkdir -p "$STATE"
echo "reminder: arm the 40-minute agent check (CronList; if none pending, CronCreate a one-shot from scripts/next-check.sh with check-prompt.md): see SKILL.md" >&2
# A unique pi session id per dispatch: reusing an id after a failed or reset attempt has made the
# provider reject the first request (HTTP 400), so never reuse one.
SESSION_ID="issue-$ISSUE-$(date +%s)"
echo "$SESSION_ID" > "$STATE/session-id"

issue_json="$(gh issue view "$ISSUE" --json number,title,body,state,labels,milestone)"
[[ "$(jq -r .state <<<"$issue_json")" == "OPEN" ]] || { echo "issue #$ISSUE is not open" >&2; exit 1; }

# Several dispatches may start at once; git refuses concurrent ref updates, so serialize this part.
lock="$ROOT/.orchestrator/.git-lock"
until mkdir "$lock" 2>/dev/null; do sleep 1; done
trap 'rmdir "$lock" 2>/dev/null || true' EXIT
git -C "$ROOT" fetch --quiet origin "$BASE"
if [[ ! -d "$WT" ]]; then
  mkdir -p "$WORKTREES"
  git -C "$ROOT" worktree add --quiet -b "$BRANCH" "$WT" "origin/$BASE"
fi
rmdir "$lock"
trap - EXIT

echo "installing dependencies in $WT"
{
  ( cd "$WT" && pnpm install --offline --frozen-lockfile )
  ( cd "$WT" && uv sync --all-packages --all-groups --quiet )
} > "$STATE/setup.log" 2>&1 || { echo "dependency setup failed, see $STATE/setup.log" >&2; exit 1; }

# A private stack for this branch (its own database in the shared Postgres, its auth sidecar and bucket), so
# nothing the agent applies or breaks touches the dev database or another branch.
stack_note=""
if [[ "${ORCH_STACK:-1}" == 1 ]] && "$SKILL_DIR/scripts/branch-stack.sh" up "$ISSUE" > "$STATE/stack-up.log" 2>&1; then
  stack_note="A private stack for this branch is running (its own database in the shared local Postgres, its auth sidecar and S3 bucket). Load its settings with: set -a; . $WT/.stack.env; set +a (database, Auth and API URLs; every command that touches a database must run with them). It already has the branch's migrations and all modules installed."
else
  stack_note="No private stack could be started (see $STATE/stack-up.log); create your own scratch database as described in your instructions and never use the shared dev database."
fi

# The repo's own skills (coding conventions, in skills/): an index, not their content, so the context stays small.
# The orchestrate skill is for the main agent only and is deliberately not listed (workers never dispatch).
skills_index="$(uv run --no-project --quiet python - "$ROOT/skills" <<'PY'
import re, sys, pathlib
for path in sorted(pathlib.Path(sys.argv[1]).glob("*.md")):
    text = path.read_text()
    name = re.search(r"^name:\s*(.+)$", text, re.M)
    desc = re.search(r"^description:\s*(.+)$", text, re.M)
    if name and desc:
        summary = desc.group(1).strip()
        summary = summary[:170].rsplit(" ", 1)[0] + "..." if len(summary) > 170 else summary
        print(f"- `skills/{path.name}` ({name.group(1).strip()}): {summary}")
PY
)"

{
  echo "Implement GitHub issue #$ISSUE: $(jq -r .title <<<"$issue_json")"
  echo
  echo "Milestone: $(jq -r '.milestone.title // "none"' <<<"$issue_json")"
  echo "Labels: $(jq -r '[.labels[].name] | join(", ")' <<<"$issue_json")"
  echo "Branch: $BRANCH (already checked out in this worktree, based on origin/$BASE)"
  echo
  echo "$stack_note"
  echo
  echo "Repository skills (conventions you must follow; read the ones that match your work, in ranges, they are about 20 KB each):"
  echo "$skills_index"
  echo "Ignore the orchestrate skill under .claude/skills: it is for the main agent and you never dispatch, push, open PRs or merge."
  echo
  echo "--- Issue ---"
  jq -r .body <<<"$issue_json"
  if [[ -f "$STATE/notes.md" ]]; then
    echo
    echo "--- Notes from the orchestrator ---"
    cat "$STATE/notes.md"
  fi
} > "$STATE/brief.md"

run_pi "$STATE/brief.md"
