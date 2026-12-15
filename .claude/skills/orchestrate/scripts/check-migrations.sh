#!/usr/bin/env bash
# Make sure every migration of the current worktree's branch is applied to its database: the ticket's own database
# when the worktree has a .stack.env (branch-stack.sh), otherwise the shared dev database `justerp_dev` of the main
# checkout's .env. Never resets anything: when an applied migration was edited since (the pre-release rule allows
# that), `erp db migrate` refuses, and the database must be recreated (`branch-stack.sh up <issue> --fresh`, or
# `branch-stack.sh dev` after dropping justerp_dev).
# Usage: run inside a ticket's worktree.
set -euo pipefail
ROOT="$(git rev-parse --show-toplevel)"
MAIN="$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")"
if [[ -f "$ROOT/.stack.env" ]]; then env_file="$ROOT/.stack.env"; else env_file="$MAIN/.env"; fi
[[ -f "$env_file" ]] || { echo "no $env_file" >&2; exit 1; }
set -a; source "$env_file"; set +a
echo "database: ${DATABASE_URL##*/} (from $env_file)"
cd "$ROOT"
uv run --all-packages --all-groups erp db status | tail -n 1
uv run --all-packages --all-groups erp db migrate
