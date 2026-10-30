#!/usr/bin/env bash
# Make sure every migration of the current worktree's branch is applied to the shared local database.
# The shared database may also hold migrations from other agents' branches, in which case
# `supabase migration up` refuses to run from this directory; then the missing ones are applied
# directly with psql in order and recorded in the migration history. Never resets anything.
# Usage: run inside a ticket's worktree.
set -euo pipefail
db() { docker exec -i supabase_db_justerp psql -U postgres -v ON_ERROR_STOP=1 -At "$@"; }

applied="$(db -c "select version from supabase_migrations.schema_migrations order by 1")"
missing=()
for f in supabase/migrations/*.sql; do
  version="$(basename "$f" | cut -d_ -f1)"
  grep -qx "$version" <<<"$applied" || missing+=("$f")
done

if [[ ${#missing[@]} -eq 0 ]]; then
  echo "all of this branch's migrations are already applied"
  exit 0
fi

if supabase migration up --local > /dev/null 2>&1; then
  echo "applied with supabase migration up: ${missing[*]}"
  exit 0
fi

echo "supabase migration up refused (the database holds migrations from other branches); applying with psql"
for f in "${missing[@]}"; do
  version="$(basename "$f" | cut -d_ -f1)"
  name="$(basename "$f" .sql | cut -d_ -f2-)"
  db < "$f" > /dev/null
  db -c "insert into supabase_migrations.schema_migrations (version, name) values ('$version', '$name')" > /dev/null
  echo "applied $f"
done
