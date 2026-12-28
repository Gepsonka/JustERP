#!/usr/bin/env bash
# Self-hosting smoke test (ARCHITECTURE.md §9.15, issue #328): the README quick
# start on a fresh checkout, then a sign-in through the web origin and an API
# call with the issued token. Needs Docker with Compose v2 (or podman with
# COMPOSE="podman compose"), curl and python3.
#
# Usage: tools/ci/selfhost-smoke.sh [--down]
#   Reads the ports from the environment or .env (created from .env.example with
#   fresh secrets when missing). --down removes the stack and its volumes afterwards.
# Set COMPOSE_PROJECT_NAME to keep it apart from another stack on the machine.
set -euo pipefail
cd "$(dirname "$0")/../.."

down=""
# The compose command: `docker compose` by default; CI sets `podman compose`.
read -r -a compose <<< "${COMPOSE:-docker compose}"
[[ "${1:-}" == --down ]] && down=1

# Fresh secrets, replacing the local-dev values of .env.example in place.
set_env() {
  local tmp
  tmp="$(mktemp)"
  grep -v "^$1=" .env > "$tmp" || true
  echo "$1=$2" >> "$tmp"
  mv "$tmp" .env
}
if [[ ! -f .env ]]; then
  cp .env.example .env
  set_env AUTH_SECRET "$(openssl rand -hex 32)"
  set_env AUTH_INTERNAL_SECRET "$(openssl rand -hex 32)"
  set_env JUSTERP_WEBHOOK_SECRET_KEY "$(openssl rand -base64 32 | tr '+/' '-_')"
fi
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }
# The shell environment wins over .env, as it does for compose's own interpolation.
web="http://127.0.0.1:${WEB_PORT:-$(env_value WEB_PORT | grep . || echo 5173)}"

jar="$(mktemp)"
answer="$(mktemp)"
cleanup() {
  rm -f "$jar" "$answer" "$answer.error"
  [[ -z "$down" ]] || "${compose[@]}" down --volumes --remove-orphans > /dev/null 2>&1 || true
}
trap cleanup EXIT

fail() {
  echo "self-hosting smoke test failed: $*" >&2
  exit 1
}
answer_start() { head -c 500 "$answer"; }
# Only the error code of the answer, for a step whose answer may hold a token.
answer_code() {
  python3 -c 'import json, re, sys
code = json.load(sys.stdin)["code"]
print(code if re.fullmatch("[A-Za-z_]{1,60}", code) else "")' < "$answer" 2> /dev/null || true
}
# request <what it is for> <curl arguments>: the answer goes to $answer.
# Anything but a 2xx ends the test with the status and what the server said
# (`said=answer_code` in front: only the code).
request() {
  local what="$1" status
  shift
  status="$(curl -sS -o "$answer" -w '%{http_code}' "$@" 2> "$answer.error")" \
    || fail "$what: no answer ($(head -c 300 "$answer.error"))"
  [[ "$status" == 2?? ]] || fail "$what: HTTP $status $("${said:-answer_start}")"
}
# read_answer <what it is for> <Python expression over the JSON `answer`>.
# Never prints the answer itself: it may hold a token.
read_answer() {
  python3 -c "import json, sys; answer = json.load(sys.stdin); print($2)" \
    < "$answer" 2> /dev/null || fail "$1: the answer is not the expected JSON"
}

"${compose[@]}" up -d --build --wait --wait-timeout 600
# --no-deps: the stack is up. Without it compose may recreate `db` for each
# run (it does under podman), dropping auth's connections mid-test.
"${compose[@]}" run --rm --no-deps migrate erp modules install --all
password="$(openssl rand -hex 16)"
printf '%s' "$password" | "${compose[@]}" run --rm --no-deps -T migrate erp tenant create smoke \
  --admin-email admin@smoke.test --with-sample-data --password-stdin --allow-remote

# The web container's Vite dev server compiles on the first request.
for _ in $(seq 1 60); do curl -sf -o /dev/null "$web/" && break; sleep 2; done
request "opening the web app" "$web/"
request "signing in" -c "$jar" -X POST "$web/auth/sign-in/email" \
  -H "Origin: $web" -H "Content-Type: application/json" \
  -d "{\"email\": \"admin@smoke.test\", \"password\": \"$password\"}"
said=answer_code request "getting an access token" -b "$jar" -H "Origin: $web" "$web/auth/token"
token="$(read_answer "getting an access token" 'answer["token"]')"
request "reading the sample customers" -H "Authorization: Bearer $token" \
  "$web/api/v1/resource/crm.Customer?limit=100"
count="$(read_answer "reading the sample customers" 'len(answer["items"])')"
[[ "$count" -gt 0 ]] || fail "signed in, but the sample customers are missing"
# An owner-connection path of the platform API (DATABASE_URL inside the
# network): an unknown runtime bundle is a clean 404, never a 500.
status="$(curl -s -o /dev/null -w '%{http_code}' "$web/api/v1/frontend-modules/smoke/1.0.0/index.js")"
[[ "$status" == 404 ]] || fail "frontend-modules answered $status, expected 404"
echo "self-hosting smoke test passed: signed in through $web and read $count sample customers"
