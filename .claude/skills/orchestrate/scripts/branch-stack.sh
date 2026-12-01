#!/usr/bin/env bash
# A private local Supabase stack for one ticket's branch: its own database, REST gateway and realtime, on its
# own ports, plus the branch's own auth sidecar (apps/auth, BetterAuth; ports 17200 and 18200
# + issue % 700, a background node process, `$STATE/auth.pid`), so the branch's migrations, pgTAP, API
# and UI can be tested without touching the shared dev stack or other branches. Branches from before
# the sidecar (no apps/auth) start without it. Studio, storage, analytics, logs, mail and
# edge functions are not started (about 650 MB per stack). A private RustFS (S3) container runs next to it
# (`justerp-b<N>-rustfs`, ports base+8/base+9, its own volume): nothing in a ticket may use another project's
# storage, in particular not the MinIO that other stacks on a developer machine keep on :9000.
#
# Usage: branch-stack.sh up <issue> [--demo]   start (or reuse) the stack, apply pending migrations,
#                                              install the modules; --demo also creates a demo tenant and login
#        branch-stack.sh migrate <issue>        apply the branch's new migrations to its stack
#        branch-stack.sh test <issue>           run pgTAP against the stack
#        branch-stack.sh env <issue>            print the path of the env file (source it: set -a; . file; set +a)
#        branch-stack.sh status [<issue>]       running stacks and their ports
#        branch-stack.sh down <issue>           stop the stack and delete its data
#
# State: .orchestrator/issue-N/stack/ (generated Supabase project dir), stack.env (URLs, the local-only
# default keys and the sidecar's generated secrets, mode 600), stack-demo.env (demo login, mode 600, never printed). A copy of stack.env is written to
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
S3_PORT=$((BASE + 8)); S3_CONSOLE_PORT=$((BASE + 9))
S3_CONTAINER="$PROJECT-rustfs"
S3_VOLUME="$PROJECT-rustfs-data"
S3_IMAGE="rustfs/rustfs:1.0.4"   # the version docker-compose.yml pins
S3_BUCKET_NAME="justerp"
# The dev credentials of docker-compose.yml (not secrets; the container listens on 127.0.0.1 only).
S3_KEY="justerp"; S3_SECRET="justerp-local-dev-only"
# The auth sidecar and the web dev server the agent runs (the Playwright port of the brief).
# The sidecar's two listeners use 17200-17899 (public) and 18200-18899 (internal): ranges free of the
# usual services (Redis 6379, Neo4j 7474/7687, ...), distinct from each other and from the other ticket
# ports. A port that is a known service anyway (Dropbox LAN sync 17500) moves 1400 up, out of both ranges.
skip_known_port() { case "$1" in 17500) echo $(($1 + 1400)) ;; *) echo "$1" ;; esac; }
AUTH_PORT="$(skip_known_port $((17200 + ISSUE % 700)))"
AUTH_INTERNAL_PORT="$(skip_known_port $((18200 + ISSUE % 700)))"
WEB_PORT=$((5200 + ISSUE % 700))
AUTH_PID="$STATE/auth.pid"
has_sidecar() { [[ -f "$SRC/apps/auth/src/main.ts" ]]; }
sidecar_installed() { [[ -d "$SRC/apps/auth/node_modules/better-auth" ]]; }

write_project() {
  mkdir -p "$DIR/supabase"
  # The branch's own config (a ticket may change it, for example to harden Auth), else the main checkout's.
  local src_config="$SRC/supabase/config.toml"; [[ -f "$src_config" ]] || src_config="$ROOT/supabase/config.toml"
  uv run --no-project --quiet python - "$src_config" "$DIR/supabase/config.toml" "$PROJECT" "$BASE" <<'PY'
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
  # machine although the services work: the keys are optional (identity is the sidecar's), the sidecar
  # secrets are generated once and kept across rewrites of the env file.
  local status anon service auth_secret internal_secret
  status="$(sb status -o env 2>/dev/null)" || status=""
  anon="$(sed -n 's/^ANON_KEY="\(.*\)"$/\1/p' <<<"$status")"
  service="$(sed -n 's/^SERVICE_ROLE_KEY="\(.*\)"$/\1/p' <<<"$status")"
  if [[ -z "$anon" && -f "$ENV_FILE" ]]; then
    anon="$(sed -n 's/^SUPABASE_ANON_KEY=//p' "$ENV_FILE")"
    service="$(sed -n 's/^SUPABASE_SERVICE_ROLE_KEY=//p' "$ENV_FILE")"
  fi
  [[ -n "$status" || -f "$ENV_FILE" ]] || return 1
  if [[ -f "$ENV_FILE" ]]; then
    auth_secret="$(sed -n 's/^AUTH_SECRET=//p' "$ENV_FILE")"
    internal_secret="$(sed -n 's/^AUTH_INTERNAL_SECRET=//p' "$ENV_FILE")"
  fi
  [[ -n "${auth_secret:-}" ]] || auth_secret="$(openssl rand -hex 32)"
  [[ -n "${internal_secret:-}" ]] || internal_secret="$(openssl rand -hex 32)"
  umask 077
  {
    # Everything the main checkout's .env defines, then the branch's own endpoints on top.
    [[ -f "$ROOT/.env" ]] && grep -vE '^(SUPABASE_[A-Z_]+|VITE_SUPABASE_[A-Z_]+|DATABASE_URL|JWT_JWKS_URL|JWT_ISS|AUTH_[A-Z_]+|VITE_AUTH_URL|S3_[A-Z_]+|S3_TEST_ENDPOINT)=' "$ROOT/.env"
    if has_sidecar; then
      echo "AUTH_PORT=$AUTH_PORT"
      echo "AUTH_URL=http://127.0.0.1:$AUTH_PORT"
      echo "AUTH_HOST=127.0.0.1"
      echo "AUTH_INTERNAL_PORT=$AUTH_INTERNAL_PORT"
      echo "AUTH_INTERNAL_HOST=127.0.0.1"
      echo "AUTH_INTERNAL_URL=http://127.0.0.1:$AUTH_INTERNAL_PORT"
      echo "AUTH_DATABASE_URL=postgresql://erp_auth:postgres@127.0.0.1:$DB_PORT/postgres"
      echo "AUTH_PUBLIC_URL=http://127.0.0.1:$WEB_PORT"
      echo "AUTH_WEB_URL=http://127.0.0.1:$WEB_PORT"
      echo "AUTH_TRUSTED_ORIGINS=http://127.0.0.1:$AUTH_PORT"
      # Every browser of a branch stack (people and Playwright) runs on this machine and reaches the sidecar
      # through the local Vite proxy, so they all share the client address 127.0.0.1 and one rate-limit
      # bucket (trusting the proxy would not separate them). Raise the limit for stacks only, as CI does;
      # deployments keep the default.
      echo "AUTH_SIGN_IN_RATE_LIMIT=1000"
      echo "AUTH_SECRET=$auth_secret"
      echo "AUTH_INTERNAL_SECRET=$internal_secret"
      echo "VITE_AUTH_URL=http://127.0.0.1:$AUTH_PORT"
      echo "JWT_JWKS_URL=http://127.0.0.1:$AUTH_PORT/auth/jwks"
      echo "JWT_ISS=http://127.0.0.1:$AUTH_PORT/auth"
      echo "JWT_AUD=authenticated"
    else
      # A branch from before the sidecar (#327) still signs in through Supabase Auth.
      echo "SUPABASE_URL=http://127.0.0.1:$API_PORT"
      echo "SUPABASE_ANON_KEY=$anon"
      echo "SUPABASE_SERVICE_ROLE_KEY=$service"
      echo "VITE_SUPABASE_URL=http://127.0.0.1:$API_PORT"
      echo "VITE_SUPABASE_ANON_KEY=$anon"
      echo "JWT_JWKS_URL=http://127.0.0.1:$API_PORT/auth/v1/.well-known/jwks.json"
      echo "JWT_ISS=http://127.0.0.1:$API_PORT/auth/v1"
    fi
    echo "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "ENGINE_DATABASE_URL=postgresql://erp_engine:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "WORKER_DATABASE_URL=postgresql://erp_worker:postgres@127.0.0.1:$DB_PORT/postgres"
    echo "S3_ENDPOINT_URL=http://127.0.0.1:$S3_PORT"
    echo "S3_TEST_ENDPOINT=http://127.0.0.1:$S3_PORT"
    echo "S3_BUCKET=$S3_BUCKET_NAME"
    echo "S3_ACCESS_KEY=$S3_KEY"
    echo "S3_SECRET_KEY=$S3_SECRET"
    echo "S3_REGION=us-east-1"
    echo "PLAYWRIGHT_PORT=$WEB_PORT"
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

# The branch's auth sidecar: one node process per stack, killed by its pid only (never by name: other
# stacks run the same command).
sidecar_running() { [[ -f "$AUTH_PID" ]] && kill -0 "$(cat "$AUTH_PID")" 2>/dev/null; }
start_sidecar() {
  # Older and docs-only branches have no sidecar; a fresh worktree may not be installed yet.
  if ! has_sidecar; then echo "note: no apps/auth in this branch, auth sidecar skipped"; return 0; fi
  if ! sidecar_installed; then
    echo "note: apps/auth has no node_modules (run pnpm install), auth sidecar skipped"
    return 0
  fi
  sidecar_running && return 0
  local port pid i
  for port in "$AUTH_PORT" "$AUTH_INTERNAL_PORT"; do
    lsof -nP -iTCP:"$port" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $port is in use" >&2; return 1; }
  done
  # The subshell keeps the stack env out of this script and `exec`s into node, so $! is node's own pid
  # (not a wrapper's) and `down` can stop it.
  (
    set -a; source "$ENV_FILE"; set +a
    cd "$SRC/apps/auth" || exit 1
    exec nohup node --disable-warning=ExperimentalWarning src/main.ts > "$STATE/auth.log" 2>&1
  ) &
  pid=$!
  echo "$pid" > "$AUTH_PID"
  for i in $(seq 1 30); do
    curl -sf -o /dev/null "http://127.0.0.1:$AUTH_PORT/health" && return 0
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  tail -n 10 "$STATE/auth.log" >&2
  return 1
}
stop_sidecar() {
  # Kill by the recorded pid only (never by name: other stacks run the same command).
  if sidecar_running; then
    local pid i
    pid="$(cat "$AUTH_PID")"
    kill "$pid" 2>/dev/null || true
    for i in $(seq 1 10); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  fi
  rm -f "$AUTH_PID"
  local port
  for port in "$AUTH_PORT" "$AUTH_INTERNAL_PORT"; do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN > /dev/null 2>&1; then
      echo "warning: port $port is still in use after stopping the sidecar (not ours? left alone)" >&2
    fi
  done
}

s3_running() { docker ps --format '{{.Names}}' | grep -qx "$S3_CONTAINER"; }
start_s3() {
  s3_running && return 0
  docker rm -f "$S3_CONTAINER" > /dev/null 2>&1 || true
  lsof -nP -iTCP:"$S3_PORT" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $S3_PORT is in use" >&2; return 1; }
  docker run -d --name "$S3_CONTAINER" \
    -p "127.0.0.1:$S3_PORT:9000" -p "127.0.0.1:$S3_CONSOLE_PORT:9001" \
    -e RUSTFS_ADDRESS=":9000" -e RUSTFS_CONSOLE_ADDRESS=":9001" -e RUSTFS_CONSOLE_ENABLE=true \
    -e RUSTFS_ACCESS_KEY="$S3_KEY" -e RUSTFS_SECRET_KEY="$S3_SECRET" \
    -v "$S3_VOLUME:/data" "$S3_IMAGE" > /dev/null
}
# Create the bucket on OUR container only (the endpoint is this stack's own port).
ensure_bucket() {
  local i
  for i in $(seq 1 30); do
    if ( set -a; source "$ENV_FILE"; set +a; cd "$SRC" && uv run --all-packages --all-groups python - <<'PY' ) 2>/dev/null
import os, sys
import boto3
from botocore.exceptions import ClientError
endpoint = os.environ["S3_ENDPOINT_URL"]
assert endpoint.startswith("http://127.0.0.1:") and not endpoint.endswith(":9000"), endpoint
client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=os.environ["S3_ACCESS_KEY"],
                      aws_secret_access_key=os.environ["S3_SECRET_KEY"], region_name="us-east-1")
try:
    client.create_bucket(Bucket=os.environ["S3_BUCKET"])
except ClientError as exc:
    if exc.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
        raise
PY
    then return 0; fi
    sleep 1
  done
  return 1
}

run_in_env() { ( set -a; source "$ENV_FILE"; set +a; cd "$SRC" && "$@" ); }

case "$cmd" in
  up)
    demo=""; [[ "${1:-}" == --demo ]] && demo=1
    write_project
    if running; then
      echo "stack $PROJECT already running (api :$API_PORT, db :$DB_PORT)"
      # --include-all: a branch that merged master may have migrations numbered below its own latest one.
      sb migration up --local --include-all > /dev/null 2>&1 || true
    else
      lsof -nP -iTCP:"$API_PORT" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $API_PORT is in use" >&2; exit 1; }
      lsof -nP -iTCP:"$DB_PORT" -sTCP:LISTEN > /dev/null 2>&1 && { echo "port $DB_PORT is in use" >&2; exit 1; }
      echo "starting $PROJECT (api :$API_PORT, db :$DB_PORT)"
      sb start -x studio,storage-api,imgproxy,mailpit,postgres-meta,edge-runtime,logflare,vector,supavisor > "$STATE/stack.log" 2>&1 \
        || { tail -n 20 "$STATE/stack.log" >&2; exit 1; }
    fi
    start_s3 || { echo "could not start RustFS" >&2; exit 1; }
    write_env || { echo "could not read the stack status" >&2; exit 1; }
    ensure_bucket || echo "warning: could not create the bucket (RustFS not ready yet?)" >&2
    start_sidecar || { echo "could not start the auth sidecar" >&2; exit 1; }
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
    sb migration up --local --include-all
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
    if running; then echo "issue $ISSUE: running, api :$API_PORT, db :$DB_PORT, s3 :$S3_PORT$(s3_running || echo ' (not running)'), auth :$AUTH_PORT$(sidecar_running || echo ' (not running)')"; else echo "issue $ISSUE: not running"; fi
    ;;
  down)
    stop_sidecar
    if [[ -d "$DIR" ]]; then
      sb stop --no-backup > /dev/null 2>&1 || true
      rm -rf "$DIR"
    fi
    docker rm -f "$S3_CONTAINER" > /dev/null 2>&1 || true
    docker volume rm "$S3_VOLUME" > /dev/null 2>&1 || true
    rm -f "$ENV_FILE" "$DEMO_FILE" "$WT/.stack.env" 2>/dev/null || true
    echo "stack $PROJECT removed"
    ;;
  *)
    sed -n 2,19p "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
