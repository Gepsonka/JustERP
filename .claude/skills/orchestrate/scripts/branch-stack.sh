#!/usr/bin/env bash
# A private local Supabase stack for one ticket's branch: its own database (with the real auth schema),
# Auth, REST gateway and realtime, on its own ports, so the branch's migrations, pgTAP, API and UI can be
# tested without touching the shared dev stack or other branches. Studio, storage, analytics, logs, mail and
# edge functions are not started (about 650 MB per stack).
#
# Usage: branch-stack.sh up <issue> [--demo]   start (or reuse) the stack, apply pending migrations,
#                                              install the modules; --demo also creates a demo tenant and login
#        branch-stack.sh migrate <issue>        apply the branch's new migrations to its stack
#        branch-stack.sh test <issue>           run pgTAP against the stack
#        branch-stack.sh env <issue>            print the path of the env file (source it: set -a; . file; set +a)
#        branch-stack.sh status [<issue>]       running stacks and their ports
#        branch-stack.sh down <issue>           stop the stack and delete its data
#
# State: .orchestrator/issue-N/stack/ (generated Supabase project dir), stack.env (URLs and the local-only
# default keys), stack-demo.env (demo login, mode 600, never printed). A copy of stack.env is written to
# <worktree>/.stack.env for the agent (ignored by git through .git/info/exclude).
source "$(dirname "$0")/common.sh"

cmd="${1:-}"
if [[ "$cmd" == status && -z "${2:-}" ]]; then
  docker ps --format '{{.Names}}\t{{.Ports}}' | grep -E '^supabase_kong_justerp-b[0-9]+' | sed 's/supabase_kong_justerp-b/issue /' || echo "no branch stacks running"
  exit 0
fi
shift || true
require_issue "${1:-}"
shift || true

PROJECT="justerp-b$ISSUE"
DIR="$STATE/stack"
ENV_FILE="$STATE/stack.env"
DEMO_FILE="$STATE/stack-demo.env"
SRC="${ORCH_STACK_SRC:-$WT}"
[[ -d "$SRC/supabase/migrations" ]] || SRC="$ROOT"   # tickets without a worktree (experiments)

# Ten ports per issue: api, db, studio, inbucket, analytics, pooler, shadow, inspector, two spare.
BASE=$((56000 + (ISSUE % 300) * 10))
API_PORT=$BASE; DB_PORT=$((BASE + 1))

write_project() {
  mkdir -p "$DIR/supabase"
  python3 - "$ROOT/supabase/config.toml" "$DIR/supabase/config.toml" "$PROJECT" "$BASE" <<'PY'
import re, sys
src, dest, project, base = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
text = open(src).read()
text = re.sub(r'^project_id\s*=.*$', f'project_id = "{project}"', text, flags=re.M)
ports = {"api": base, "db": base + 1, "studio": base + 2}

def set_port(section: str, key: str, value: int, body: str) -> str:
    pattern = re.compile(rf'(^\[{re.escape(section)}\]\n(?:(?!^\[).*\n)*?)(^{key}\s*=\s*)\d+', re.M)
    if pattern.search(body):
        return pattern.sub(lambda m: f'{m.group(1)}{m.group(2)}{value}', body, count=1)
    return body + f'\n[{section}]\n{key} = {value}\n' if not re.search(rf'^\[{re.escape(section)}\]', body, re.M) \
        else re.sub(rf'^(\[{re.escape(section)}\]\n)', lambda m: f'{m.group(1)}{key} = {value}\n', body, count=1, flags=re.M)

for section, port in ports.items():
    text = set_port(section, "port", port, text)
text = set_port("db", "shadow_port", base + 6, text)
text = set_port("inbucket", "port", base + 3, text)
text = set_port("analytics", "port", base + 4, text)
text = set_port("db.pooler", "port", base + 5, text)
text = set_port("edge_runtime", "inspector_port", base + 7, text)
open(dest, "w").write(text)
PY
  # The project dir only links to the branch's files, so new migrations and tests are seen at once.
  for d in migrations tests; do
    [[ -d "$SRC/supabase/$d" ]] && ln -sfn "$SRC/supabase/$d" "$DIR/supabase/$d"
  done
}

running() { docker ps --format '{{.Names}}' | grep -qx "supabase_db_$PROJECT"; }
sb() { supabase --workdir "$DIR" "$@"; }

write_env() {
  # `supabase status` refuses to answer while Docker marks a container unhealthy, which happens on a busy
  # machine although the services work: fall back to the keys stored by an earlier run (they are the CLI's
  # fixed local defaults, the same for every stack).
  local status anon service
  status="$(sb status -o env 2>/dev/null)" || status=""
  anon="$(sed -n 's/^ANON_KEY="\(.*\)"$/\1/p' <<<"$status")"
  service="$(sed -n 's/^SERVICE_ROLE_KEY="\(.*\)"$/\1/p' <<<"$status")"
  if [[ -z "$anon" && -f "$ENV_FILE" ]]; then
    anon="$(sed -n 's/^SUPABASE_ANON_KEY=//p' "$ENV_FILE")"
    service="$(sed -n 's/^SUPABASE_SERVICE_ROLE_KEY=//p' "$ENV_FILE")"
  fi
  [[ -n "$anon" && -n "$service" ]] || return 1
  umask 077
  {
    # Everything the main checkout's .env defines, then the branch's own endpoints on top.
    [[ -f "$ROOT/.env" ]] && grep -vE '^(SUPABASE_URL|SUPABASE_ANON_KEY|SUPABASE_SERVICE_ROLE_KEY|DATABASE_URL|JWT_JWKS_URL|JWT_ISS|VITE_SUPABASE_URL|VITE_SUPABASE_ANON_KEY)=' "$ROOT/.env"
    echo "SUPABASE_URL=http://127.0.0.1:$API_PORT"
    echo "SUPABASE_ANON_KEY=$anon"
    echo "SUPABASE_SERVICE_ROLE_KEY=$service"
    echo "VITE_SUPABASE_URL=http://127.0.0.1:$API_PORT"
    echo "VITE_SUPABASE_ANON_KEY=$anon"
    echo "JWT_JWKS_URL=http://127.0.0.1:$API_PORT/auth/v1/.well-known/jwks.json"
    echo "JWT_ISS=http://127.0.0.1:$API_PORT/auth/v1"
    echo "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "ENGINE_DATABASE_URL=postgresql://erp_engine:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "WORKER_DATABASE_URL=postgresql://erp_worker:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "BRANCH_STACK=$PROJECT"
    echo "BRANCH_STACK_DIR=$DIR"
  } > "$ENV_FILE"
  if [[ -d "$WT" ]]; then
    cp "$ENV_FILE" "$WT/.stack.env"
    # Worktrees share the main repository's exclude file.
    local exclude; exclude="$(git -C "$ROOT" rev-parse --path-format=absolute --git-path info/exclude)"
    grep -qx '/.stack.env' "$exclude" 2>/dev/null || echo '/.stack.env' >> "$exclude"
  fi
}

run_in_env() { ( set -a; source "$ENV_FILE"; set +a; cd "$SRC" && "$@" ); }

case "$cmd" in
  up)
    demo=""; [[ "${1:-}" == --demo ]] && demo=1
    write_project
    if running; then
      echo "stack $PROJECT already running (api :$API_PORT, db :$DB_PORT)"
      sb migration up --local > /dev/null 2>&1 || true
    else
      lsof -nP -iTCP:"$API_PORT" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $API_PORT is in use" >&2; exit 1; }
      lsof -nP -iTCP:"$DB_PORT" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $DB_PORT is in use" >&2; exit 1; }
      echo "starting $PROJECT (api :$API_PORT, db :$DB_PORT)"
      sb start -x studio,storage-api,imgproxy,mailpit,postgres-meta,edge-runtime,logflare,vector,supavisor > "$STATE/stack.log" 2>&1 \
        || { tail -n 20 "$STATE/stack.log" >&2; exit 1; }
    fi
    write_env || { echo "could not read the stack status" >&2; exit 1; }
    run_in_env uv run --all-packages --all-groups erp modules install --all > "$STATE/stack-modules.log" 2>&1 \
      || { tail -n 10 "$STATE/stack-modules.log" >&2; echo "modules install failed" >&2; exit 1; }
    if [[ -n "$demo" && ! -f "$DEMO_FILE" ]]; then
      password="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)"
      umask 077
      printf 'DEMO_EMAIL=demo@branch.test\nDEMO_PASSWORD=%s\n' "$password" > "$DEMO_FILE"
      printf '%s' "$password" | run_in_env uv run --all-packages --all-groups erp tenant create demo \
        --admin-email demo@branch.test --with-sample-data --password-stdin > "$STATE/stack-demo.log" 2>&1 \
        || { rm -f "$DEMO_FILE"; tail -n 10 "$STATE/stack-demo.log" >&2; echo "demo tenant failed" >&2; exit 1; }
    fi
    echo "ready: env $ENV_FILE$([[ -d "$WT" ]] && echo ", copy at $WT/.stack.env")"
    ;;
  migrate)
    running || { echo "stack $PROJECT is not running" >&2; exit 1; }
    write_project
    sb migration up --local
    ;;
  test)
    running || { echo "stack $PROJECT is not running" >&2; exit 1; }
    write_project
    sb test db
    ;;
  env)
    [[ -f "$ENV_FILE" ]] || { echo "no stack for issue $ISSUE" >&2; exit 1; }
    echo "$ENV_FILE"
    ;;
  status)
    if running; then echo "issue $ISSUE: running, api :$API_PORT, db :$DB_PORT"; else echo "issue $ISSUE: not running"; fi
    ;;
  down)
    if [[ -d "$DIR" ]]; then
      sb stop --no-backup > /dev/null 2>&1 || true
      rm -rf "$DIR"
    fi
    rm -f "$ENV_FILE" "$DEMO_FILE" "$WT/.stack.env" 2>/dev/null || true
    echo "stack $PROJECT removed"
    ;;
  *)
    sed -n 2,19p "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
