#!/usr/bin/env bash
# Print the cron expression ("M H d m *") for the next agent check, 40 minutes from now (override with
# ORCH_CHECK_MINUTES). Used with CronCreate (recurring:false) and the prompt in ../check-prompt.md.
set -euo pipefail
minutes="${ORCH_CHECK_MINUTES:-40}"
if date -v+1M '+%M' > /dev/null 2>&1; then
  date -v+"${minutes}"M '+%M %H %d %m *'      # BSD/macOS
else
  date -d "+${minutes} minutes" '+%M %H %d %m *'   # GNU
fi
