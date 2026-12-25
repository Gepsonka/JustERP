#!/usr/bin/env bash
# Create (once) a sign-in user in the LOCAL auth sidecar for manual testing, and store its credentials in
# .orchestrator/test-user.env (gitignored). Never prints the password. Local sidecar only.
# The sidecar URLs and internal secret come from the main checkout's .env (VITE_AUTH_URL for the public
# listener, AUTH_INTERNAL_URL and AUTH_INTERNAL_SECRET for the engine-only admin API).
# Usage: test-user.sh
source "$(dirname "$0")/common.sh"

[[ -f "$ROOT/.env" ]] || { echo "no $ROOT/.env (copy .env.example)" >&2; exit 1; }
AUTH_URL="$(sed -n 's/^VITE_AUTH_URL=//p' "$ROOT/.env" | tail -n 1)"
AUTH_INTERNAL_URL="$(sed -n 's/^AUTH_INTERNAL_URL=//p' "$ROOT/.env" | tail -n 1)"
AUTH_INTERNAL_SECRET="$(sed -n 's/^AUTH_INTERNAL_SECRET=//p' "$ROOT/.env" | tail -n 1)"
AUTH_WEB_URL="$(sed -n 's/^AUTH_WEB_URL=//p' "$ROOT/.env" | tail -n 1)"
[[ "${AUTH_URL:-}" =~ ^http://(127\.0\.0\.1|localhost): ]] || { echo "the auth sidecar is not local (VITE_AUTH_URL=${AUTH_URL:-unset})" >&2; exit 1; }
[[ "${AUTH_INTERNAL_URL:-}" =~ ^http://(127\.0\.0\.1|localhost): ]] || { echo "the auth sidecar internal API is not local (AUTH_INTERNAL_URL=${AUTH_INTERNAL_URL:-unset})" >&2; exit 1; }
[[ -n "$AUTH_INTERNAL_SECRET" ]] || { echo "AUTH_INTERNAL_SECRET is not set in $ROOT/.env" >&2; exit 1; }
curl -sf -o /dev/null "$AUTH_URL/health" || { echo "the auth sidecar is not running at $AUTH_URL" >&2; exit 1; }

creds="$ROOT/.orchestrator/test-user.env"
if [[ -f "$creds" ]]; then
  # The stored credentials only count if the user still signs in (a database reset removes it).
  ( set -a; source "$creds"; set +a
    curl -sf -o /dev/null -X POST "$AUTH_URL/auth/sign-in/email" -H "Origin: ${AUTH_WEB_URL:-$AUTH_URL}" \
      -H "Content-Type: application/json" -d "{\"email\": \"$TEST_USER_EMAIL\", \"password\": \"$TEST_USER_PASSWORD\"}" ) \
    && { echo "test user already exists; credentials in $creds"; exit 0; }
  echo "stored test user no longer signs in; recreating"
  rm -f "$creds"
fi
mkdir -p "$ROOT/.orchestrator"

email="orchestrator@justerp.test"
password="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)"
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$AUTH_INTERNAL_URL/internal/v1/users" \
  -H "Authorization: Bearer $AUTH_INTERNAL_SECRET" -H "Content-Type: application/json" \
  -d "{\"email\": \"$email\", \"password\": \"$password\", \"email_verified\": true}")"
if [[ "$code" == 409 ]]; then
  # Registered earlier with a password we no longer have: set a new one.
  # Identity lives in its own database since #362: IDENTITY_DATABASE_URL, else DATABASE_URL with "_identity"
  # appended to the database name (before any query string). Checkouts older than #362 keep it in the main one.
  identity_url="$(sed -n 's/^IDENTITY_DATABASE_URL=//p' "$ROOT/.env" | tail -n 1)"
  if [[ -z "$identity_url" ]]; then
    identity_url="$(sed -n 's/^DATABASE_URL=//p' "$ROOT/.env" | tail -n 1)"
    if [[ -d "$ROOT/db/identity/migrations" ]]; then
      query=""
      [[ "$identity_url" == *\?* ]] && query="?${identity_url#*\?}"
      identity_url="${identity_url%%\?*}_identity$query"
    fi
  fi
  id="$(psql "$identity_url" -Atc "select id from identity.\"user\" where email = '$email'")"
  code="$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$AUTH_INTERNAL_URL/internal/v1/users/$id" \
    -H "Authorization: Bearer $AUTH_INTERNAL_SECRET" -H "Content-Type: application/json" \
    -d "{\"password\": \"$password\"}")"
fi
[[ "$code" == 200 || "$code" == 201 ]] || { echo "creating the test user failed (HTTP $code)" >&2; exit 1; }

umask 077
printf 'TEST_USER_EMAIL=%s\nTEST_USER_PASSWORD=%s\n' "$email" "$password" > "$creds"
echo "created $email; credentials in $creds"
