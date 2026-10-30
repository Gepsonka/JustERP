#!/usr/bin/env bash
# Create (once) a sign-in user in the LOCAL Supabase for manual testing, and store its credentials in
# .orchestrator/test-user.env (gitignored). Never prints the password. Local Supabase only.
# Usage: test-user.sh
source "$(dirname "$0")/common.sh"

creds="$ROOT/.orchestrator/test-user.env"
if [[ -f "$creds" ]]; then
  echo "test user already exists; credentials in $creds"
  exit 0
fi
mkdir -p "$ROOT/.orchestrator"

eval "$(cd "$ROOT" && supabase status -o env 2>/dev/null | grep -E '^(API_URL|SERVICE_ROLE_KEY)=')"
[[ "${API_URL:-}" =~ ^http://(127\.0\.0\.1|localhost): ]] || { echo "local Supabase is not running (API_URL=${API_URL:-unset})" >&2; exit 1; }

email="orchestrator@justerp.test"
password="$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-24)"
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API_URL/auth/v1/admin/users" \
  -H "apikey: $SERVICE_ROLE_KEY" -H "Authorization: Bearer $SERVICE_ROLE_KEY" -H "Content-Type: application/json" \
  -d "{\"email\": \"$email\", \"password\": \"$password\", \"email_confirm\": true}")"
[[ "$code" == 200 || "$code" == 201 ]] || { echo "creating the test user failed (HTTP $code)" >&2; exit 1; }

umask 077
printf 'TEST_USER_EMAIL=%s\nTEST_USER_PASSWORD=%s\n' "$email" "$password" > "$creds"
echo "created $email; credentials in $creds"
