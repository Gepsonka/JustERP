#!/usr/bin/env bash
# Merge origin/<base> into a throwaway checkout of the current branch and verify that the result is
# still valid: every pyproject.toml parses and uv.lock is current. A merge can be textually clean
# and still produce a broken file (for example a duplicated TOML table).
# Usage: run inside a ticket's worktree: check-merged-files.sh [base-branch]
set -euo pipefail
base="${1:-master}"
dir="$(mktemp -d)"
trap 'git worktree remove --force "$dir" 2>/dev/null || true; rm -rf "$dir"' EXIT
git worktree add -q --detach "$dir" HEAD
cd "$dir"
git merge --no-commit --no-ff -q "origin/$base" > /dev/null 2>&1 || { echo "merge with $base conflicts"; exit 1; }
uv run --no-project --quiet python - <<'PY'
import glob, tomllib
for f in glob.glob("**/pyproject.toml", recursive=True):
    if "node_modules" in f or ".venv" in f:
        continue
    with open(f, "rb") as fh:
        tomllib.load(fh)
PY
uv lock --check
