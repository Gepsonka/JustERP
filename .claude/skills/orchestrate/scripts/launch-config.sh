#!/usr/bin/env bash
# Add (or refresh) the built-in browser launch configuration "issue-<n>" in .claude/launch.json,
# which runs serve.sh for that ticket. Prints the configuration name to pass to preview_start.
# Usage: launch-config.sh <issue-number>
source "$(dirname "$0")/common.sh"
require_issue "${1:-}"
read -r WEB_PORT _ <<<"$(ports "$ISSUE")"

file="$ROOT/.claude/launch.json"
[[ -f "$file" ]] || echo '{"version": "0.0.1", "configurations": []}' > "$file"

tmp="$(mktemp)"
jq --arg name "issue-$ISSUE" --arg issue "$ISSUE" --argjson port "$WEB_PORT" --arg serve "$SKILL_DIR/scripts/serve.sh" '
  .configurations = ([.configurations[] | select(.name != $name)] + [{
    name: $name,
    runtimeExecutable: "bash",
    runtimeArgs: [$serve, $issue],
    port: $port
  }])' "$file" > "$tmp"
mv "$tmp" "$file"
echo "issue-$ISSUE"
