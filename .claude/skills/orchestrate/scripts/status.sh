#!/usr/bin/env bash
# List every dispatched ticket with its status, round and branch.
source "$(dirname "$0")/common.sh"

shopt -s nullglob
dirs=("$ROOT"/.orchestrator/issue-*/)
if [[ ${#dirs[@]} -eq 0 ]]; then
  echo "No tickets dispatched."
  exit 0
fi

printf '%-8s %-14s %-6s %-22s %s\n' ISSUE STATUS ROUND BRANCH "LAST LOG LINE"
for d in "${dirs[@]}"; do
  n="${d%/}"; n="${n##*issue-}"
  status="$(cat "$d/status" 2>/dev/null || echo unknown)"
  rounds="$(cat "$d/rounds" 2>/dev/null || echo 0)"
  last="$(tail -n 1 "$d/round-$rounds.log" 2>/dev/null | cut -c1-60 || true)"
  printf '%-8s %-14s %-6s %-22s %s\n' "#$n" "$status" "$rounds" "pi/issue-$n" "$last"
done
