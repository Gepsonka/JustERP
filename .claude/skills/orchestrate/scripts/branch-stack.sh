#!/usr/bin/env bash
# A private stack for one ticket's branch on the shared local services (see instance.sh): its own database
# `justerp_issue_<N>` in the one Postgres instance (`justerp-pg`, plain Postgres 17 plus pgTAP), its own bucket
# `justerp-issue-<N>` in the shared RustFS (`justerp-rustfs`), and the branch's own auth sidecar (apps/auth,
# BetterAuth; ports 17200 and 18200 + issue % 700, a background node process, `$STATE/auth.pid`). The branch's
# migrations, pgTAP, API and UI are tested without touching the dev database or other branches. A branch without
# apps/auth (or without its node_modules) starts without the sidecar.
#
# Usage: branch-stack.sh up <issue> [--demo] [--fresh]   start the shared services if needed, create the database (a
#                                                       stale one, whose applied migrations were edited, is dropped and
#                                                       recreated; --fresh always recreates it), apply the migrations,
#                                                       install the modules; --demo also creates a demo tenant and login
#        branch-stack.sh migrate <issue>        apply the branch's new migrations to its database
#        branch-stack.sh test <issue>           run pgTAP against it (erp db test)
#        branch-stack.sh env <issue>            print the path of the env file (source it: set -a; . file; set +a)
#        branch-stack.sh status [<issue>]       ticket databases and their sidecars
#        branch-stack.sh down <issue>           stop the sidecar, drop the database, remove the bucket
#        branch-stack.sh dev                    create (once) and migrate the shared dev database `justerp_dev` from
#                                               the main checkout (no sidecar; the main checkout's .env points at it)
#
# State: .orchestrator/issue-N/stack.env (URLs, the local-only default keys and the sidecar's generated secrets, mode
# 600), stack-demo.env (demo login, mode 600, never printed). A copy of stack.env is written to <worktree>/.stack.env
# for the agent (ignored by git through .git/info/exclude). The instance and RustFS keep running after `down`.
source "$(dirname "$0")/common.sh"
source "$(dirname "$0")/instance.sh"

cmd="${1:-}"
if [[ "$cmd" == status && -z "${2:-}" ]]; then
  container_running "$PG_CONTAINER" || { echo "$PG_CONTAINER is not running"; exit 0; }
  pg_admin -c "select datname from pg_database where datname like 'justerp\_%' order by 1" | sed 's/^/database /'
  exit 0
fi
if [[ "$cmd" == dev ]]; then
  instance_lock || exit 1
  trap instance_unlock EXIT
  ensure_pg_instance "$ROOT" || exit 1
  database_exists justerp_dev || create_database justerp_dev
  ( cd "$ROOT" && export DATABASE_URL="$PG_ADMIN/justerp_dev" \
      && uv run --all-packages --all-groups erp db migrate && uv run --all-packages --all-groups erp modules install --all )
  exit $?
fi
shift || true
require_issue "${1:-}"
shift || true

PROJECT="justerp-b$ISSUE"
DATABASE="justerp_issue_$ISSUE"
BUCKET="justerp-issue-$ISSUE"
ENV_FILE="$STATE/stack.env"
DEMO_FILE="$STATE/stack-demo.env"
SRC="${ORCH_STACK_SRC:-$WT}"
[[ -d "$SRC/db/migrations" ]] || SRC="$ROOT"   # tickets without a worktree (experiments)

# The auth sidecar and the web dev server the agent runs (the Playwright port of the brief).
# The sidecar's two listeners use 17200-17899 (public) and 18200-18899 (internal): ranges free of the
# usual services (Redis 6379, Neo4j 7474/7687, ...), distinct from each other and from the other ticket
# ports. A port that is a known service anyway (Dropbox LAN sync 17500) moves 1400 up, out of both ranges.
skip_known_port() { case "$1" in 17500) echo $(($1 + 1400)) ;; *) echo "$1" ;; esac; }
AUTH_PORT="$(skip_known_port $((17200 + ISSUE % 700)))"
# The API's own internal listener (the token-claims endpoint the sidecar calls, #362): 19200-19899, past both
# sidecar ranges and the 17500 -> 18900 move.
ENGINE_INTERNAL_PORT=$((19200 + ISSUE % 700))
AUTH_INTERNAL_PORT="$(skip_known_port $((18200 + ISSUE % 700)))"
WEB_PORT=$((5200 + ISSUE % 700))
AUTH_PID="$STATE/auth.pid"
has_sidecar() { [[ -f "$SRC/apps/auth/src/main.ts" ]]; }
sidecar_installed() { [[ -d "$SRC/apps/auth/node_modules/better-auth" ]]; }
# Branches with an identity database of their own (#362) keep the sign-in tables in `<db>_identity`;
# older branches keep them in the main database.
has_identity_database() { [[ -d "$SRC/db/identity/migrations" ]]; }
IDENTITY_DATABASE="$DATABASE"
has_identity_database && IDENTITY_DATABASE="${DATABASE}_identity"

write_env() {
  # The sidecar secrets are generated once and kept across rewrites of the env file.
  local auth_secret internal_secret
  if [[ -f "$ENV_FILE" ]]; then
    auth_secret="$(sed -n 's/^AUTH_SECRET=//p' "$ENV_FILE")"
    internal_secret="$(sed -n 's/^AUTH_INTERNAL_SECRET=//p' "$ENV_FILE")"
  fi
  [[ -n "${auth_secret:-}" ]] || auth_secret="$(openssl rand -hex 32)"
  [[ -n "${internal_secret:-}" ]] || internal_secret="$(openssl rand -hex 32)"
  mkdir -p "$STATE"
  umask 077
  {
    # Everything the main checkout's .env defines, then the branch's own endpoints on top.
    [[ -f "$ROOT/.env" ]] && grep -vE '^([A-Z_]*DATABASE_URL|JWT_JWKS_URL|JWT_ISS|AUTH_[A-Z_]+|VITE_AUTH_URL|S3_[A-Z_]+|S3_TEST_ENDPOINT)=' "$ROOT/.env"
    echo "AUTH_PORT=$AUTH_PORT"
    echo "AUTH_URL=http://127.0.0.1:$AUTH_PORT"
    echo "AUTH_HOST=127.0.0.1"
    echo "AUTH_INTERNAL_PORT=$AUTH_INTERNAL_PORT"
    echo "AUTH_INTERNAL_HOST=127.0.0.1"
    echo "AUTH_INTERNAL_URL=http://127.0.0.1:$AUTH_INTERNAL_PORT"
    # The sidecar connects only to the identity database `erp db migrate` creates next to the main one (#362).
    echo "AUTH_DATABASE_URL=postgresql://erp_auth:postgres@$PG_HOST/$IDENTITY_DATABASE"
    # The sidecar gets token claims from the ticket's API on its internal listener (never the public port).
    echo "ENGINE_INTERNAL_HOST=127.0.0.1"
    echo "ENGINE_INTERNAL_PORT=$ENGINE_INTERNAL_PORT"
    echo "ENGINE_INTERNAL_URL=http://127.0.0.1:$ENGINE_INTERNAL_PORT"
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
    echo "DATABASE_URL=$PG_ADMIN/$DATABASE"
    echo "S3_ENDPOINT_URL=http://127.0.0.1:$S3_PORT"
    echo "S3_TEST_ENDPOINT=http://127.0.0.1:$S3_PORT"
    echo "S3_BUCKET=$BUCKET"
    echo "S3_ACCESS_KEY=$S3_KEY"
    echo "S3_SECRET_KEY=$S3_SECRET"
    echo "S3_REGION=us-east-1"
    echo "PLAYWRIGHT_PORT=$WEB_PORT"
    echo "BRANCH_STACK=$PROJECT"
    echo "BRANCH_DATABASE=$DATABASE"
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

# The identity database goes with the main one; a branch without one has nothing extra to drop.
drop_identity_database() { has_identity_database || return 0; drop_database "$IDENTITY_DATABASE" > /dev/null; }

run_in_env() { ( set -a; source "$ENV_FILE"; set +a; cd "$SRC" && "$@" ); }
erp() { run_in_env uv run --all-packages --all-groups erp "$@"; }

case "$cmd" in
  up)
    demo=""; fresh=""
    for arg in "$@"; do
      case "$arg" in --demo) demo=1 ;; --fresh) fresh=1 ;; *) echo "unknown flag $arg" >&2; exit 2 ;; esac
    done
    # Serialized with every other user of the instance (instance.sh): creating the containers and the first
    # migration (which creates the cluster-wide roles) must not race another ticket's first start.
    instance_lock || exit 1
    trap instance_unlock EXIT
    ensure_pg_instance "$SRC" || exit 1
    ensure_s3_instance || { echo "could not start RustFS" >&2; exit 1; }
    write_env
    if [[ -n "$fresh" ]] && database_exists "$DATABASE"; then
      stop_sidecar
      drop_database "$DATABASE" > /dev/null
      drop_identity_database
      rm -f "$DEMO_FILE"
    fi
    database_exists "$DATABASE" || create_database "$DATABASE"
    if ! erp db migrate > "$STATE/stack-migrate.log" 2>&1; then
      # Pre-release rule: historical migrations may be edited, so a database built from older files is stale.
      if grep -q "was modified after it was applied\|was applied as" "$STATE/stack-migrate.log"; then
        echo "database $DATABASE is stale (an applied migration changed); recreating it"
        stop_sidecar
        drop_database "$DATABASE" > /dev/null && drop_identity_database && create_database "$DATABASE"
        rm -f "$DEMO_FILE"
        erp db migrate > "$STATE/stack-migrate.log" 2>&1 \
          || { tail -n 10 "$STATE/stack-migrate.log" >&2; echo "migrations failed" >&2; exit 1; }
      else
        tail -n 10 "$STATE/stack-migrate.log" >&2; echo "migrations failed" >&2; exit 1
      fi
    fi
    instance_unlock
    trap - EXIT
    s3_bucket create "$BUCKET" "$SRC" || echo "warning: could not create the bucket (RustFS not ready yet?)" >&2
    start_sidecar || { echo "could not start the auth sidecar" >&2; exit 1; }
    erp modules install --all > "$STATE/stack-modules.log" 2>&1 \
      || { tail -n 10 "$STATE/stack-modules.log" >&2; echo "modules install failed" >&2; exit 1; }
    if [[ -n "$demo" && ! -f "$DEMO_FILE" ]]; then
      password="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)"
      umask 077
      printf 'DEMO_EMAIL=demo@branch.test\nDEMO_PASSWORD=%s\n' "$password" > "$DEMO_FILE"
      printf '%s' "$password" | erp tenant create demo \
        --admin-email demo@branch.test --with-sample-data --password-stdin > "$STATE/stack-demo.log" 2>&1 \
        || { rm -f "$DEMO_FILE"; tail -n 10 "$STATE/stack-demo.log" >&2; echo "demo tenant failed" >&2; exit 1; }
    fi
    echo "ready: database $DATABASE on :$PG_PORT, env $ENV_FILE$([[ -d "$WT" ]] && echo ", copy at $WT/.stack.env")"
    ;;
  migrate)
    database_exists "$DATABASE" || { echo "no database $DATABASE (run up first)" >&2; exit 1; }
    erp db migrate
    ;;
  test)
    database_exists "$DATABASE" || { echo "no database $DATABASE (run up first)" >&2; exit 1; }
    erp db test
    ;;
  env)
    [[ -f "$ENV_FILE" ]] || { echo "no stack for issue $ISSUE" >&2; exit 1; }
    echo "$ENV_FILE"
    ;;
  status)
    if container_running "$PG_CONTAINER" && database_exists "$DATABASE"; then
      echo "issue $ISSUE: database $DATABASE on :$PG_PORT, s3 :$S3_PORT bucket $BUCKET$(container_running "$S3_CONTAINER" || echo ' (not running)'), auth :$AUTH_PORT$(sidecar_running || echo ' (not running)')"
    else
      echo "issue $ISSUE: no database"
    fi
    ;;
  down)
    stop_sidecar
    if container_running "$PG_CONTAINER"; then drop_database "$DATABASE" > /dev/null || true; drop_identity_database || true; fi
    if container_running "$S3_CONTAINER"; then s3_bucket remove "$BUCKET" "$SRC" || echo "warning: bucket $BUCKET not removed" >&2; fi
    rm -f "$ENV_FILE" "$DEMO_FILE" "$WT/.stack.env" 2>/dev/null || true
    echo "stack $PROJECT removed (database $DATABASE$(has_identity_database && echo " and $IDENTITY_DATABASE") dropped)"
    ;;
  *)
    sed -n 2,24p "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
    ;;
esac
