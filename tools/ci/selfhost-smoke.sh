#!/usr/bin/env bash
# Self-hosting smoke test (ARCHITECTURE.md §9.15, issue #328): the README quick
# start on a fresh checkout, then a sign-in through the web origin and an API
# call with the issued token. Needs Docker with Compose v2, curl and python3.
#
# Usage: tools/ci/selfhost-smoke.sh [--down]
#   Reads the ports from .env (created from .env.example with fresh secrets when
#   missing). --down removes the stack and its volumes afterwards.
# Set COMPOSE_PROJECT_NAME to keep it apart from another stack on the machine.
set -euo pipefail
cd "$(dirname "$0")/../.."

down=""
[[ "${1:-}" == --down ]] && down=1

if [[ ! -f .env ]]; then
  cp .env.example .env
  {
    echo "AUTH_SECRET=$(openssl rand -hex 32)"
    echo "AUTH_INTERNAL_SECRET=$(openssl rand -hex 32)"
  } >> .env
fi
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }
web="http://127.0.0.1:$(env_value WEB_PORT | grep . || echo 5173)"

cleanup() { [[ -z "$down" ]] || docker compose down --volumes --remove-orphans > /dev/null 2>&1 || true; }
trap cleanup EXIT

docker compose up -d --build --wait --wait-timeout 600
docker compose run --rm migrate erp modules install --all
password="$(openssl rand -hex 16)"
printf '%s' "$password" | docker compose run --rm -T migrate erp tenant create smoke \
  --admin-email admin@smoke.test --with-sample-data --password-stdin --allow-remote

jar="$(mktemp)"
# The web container's Vite dev server compiles on the first request.
for _ in $(seq 1 60); do curl -sf -o /dev/null "$web/" && break; sleep 2; done
curl -sf -o /dev/null -c "$jar" -X POST "$web/auth/sign-in/email" \
  -H "Origin: $web" -H "Content-Type: application/json" \
  -d "{\"email\": \"admin@smoke.test\", \"password\": \"$password\"}"
token="$(curl -sf -b "$jar" -H "Origin: $web" "$web/auth/token" \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')"
rm -f "$jar"
count="$(curl -sf -H "Authorization: Bearer $token" "$web/api/v1/resource/crm.Customer?limit=100" \
  | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["items"]))')"
[[ "$count" -gt 0 ]] || { echo "signed in, but the sample customers are missing" >&2; exit 1; }
echo "self-hosting smoke test passed: signed in through $web and read $count sample customers"
