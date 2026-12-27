---
title: "Auth sidecar"
---

# Auth sidecar (`ARCHITECTURE.md` §15.1)

Identity is served by a small Node service, `apps/auth` (pnpm package
`@justerp/auth`), built on [BetterAuth](https://www.better-auth.com/)
1.7.25. It owns email and password sign-in, sessions, email verification,
password reset, sign-in rate limiting and access-token issuance. Tenancy,
roles, memberships and invitations stay in the kernel (`core.*`); the
BetterAuth organization plugin is not used. Its data lives in its own
identity database, which only the sidecar connects to at run time
([ADR 0012](adr/0012-identity-database.md)).

## Layout

| Path                               | Purpose                                                                                      |
| ---------------------------------- | -------------------------------------------------------------------------------------------- |
| `src/main.ts`                      | Entry point: identity-database pool as `erp_auth` (`identity` on the search path), server    |
| `src/config.ts`                    | The only reader of `process.env`; missing required values fail at startup                    |
| `src/auth.ts`                      | BetterAuth options (rate limit), the JWT plugin, claims from the engine's internal endpoint  |
| `src/schema.ts`                    | Table and snake_case column mapping onto the `identity` schema                               |
| `src/server.ts`                    | Two HTTP listeners: public (`/auth/*`, `/health`) and internal (`/internal/v1/*`, `/health`) |
| `src/internal.ts`                  | Engine-only admin API                                                                        |
| `src/mailer.ts`                    | Invitation, verification and recovery mail over the `JUSTERP_SMTP_*` relay                   |
| `scripts/generate-schema.ts`       | Prints the SQL BetterAuth would create for the current options                               |
| `tests/schema-drift.test.ts`       | Fails when BetterAuth's expected schema and the identity migration differ                    |
| `tests/sidecar.test.ts`, `helpers` | End-to-end tests over BetterAuth's in-memory adapter (no database)                           |
| `Dockerfile`                       | Node 22 image, build context is the repository root                                          |

TypeScript runs directly through Node 22 type stripping: there is no build
step, so relative imports carry their `.ts` extension.

## Running it

After `docker compose up -d --wait db` (plain Postgres 17) and
`uv run erp db migrate` (which also creates and migrates the identity
database, `justerp_identity`):

```bash
set -a; . ./.env; set +a
pnpm --filter @justerp/auth dev    # public :8001, internal :8002, watch mode
curl -s http://127.0.0.1:8001/health
curl -s http://127.0.0.1:8002/health
```

Or `docker compose up auth`. The web app forwards `/auth/` to the sidecar
(the Vite dev proxy targets `VITE_AUTH_URL`; the production nginx has
`location /auth/`), so the session cookie is first-party and httpOnly.

Unit and end-to-end tests need no database:

```bash
pnpm --filter @justerp/auth test
pnpm --filter @justerp/auth typecheck
```

## Tokens and claims

The JWT plugin issues ES256 access tokens valid for one hour, served by
`GET /auth/token` and published at `GET /auth/jwks`; the API verifies them
with `JWT_JWKS_URL`, `JWT_ISS` and `JWT_AUD`. While the sidecar doesn't
answer, the API uses known keys for up to `JWKS_MAX_AGE_SECONDS` (one hour, the
lifetime of a token; keep the two equal) and otherwise answers 503, never 401.
In the web app only a clear answer ends a session, not a missing one
(`isUnanswered` in `apps/web/src/app/session.ts`). The payload is the user's
`email` plus the claims the engine builds (`tenant_id`, `principal_type`,
`roles`, `platform_admin`; `erp_core.kernel.claims`): the sidecar's JWT payload callback calls the API's
`GET /internal/v1/token-claims/{user_id}` at `ENGINE_INTERNAL_URL` with
`Authorization: Bearer <AUTH_INTERNAL_SECRET>`. That URL is the API's
internal listener (`ENGINE_INTERNAL_HOST`/`ENGINE_INTERNAL_PORT`, 8003 in
compose and Helm), a port of its own that the API binds at startup (a taken
port stops it) and that deployments never publish or route; the public API
port answers 404 for `/internal/*`. The API compares the secret in constant
time and answers 503 while it is unset and 401 on a wrong one. The sidecar
accepts only the claims shape the engine builds (`tenant_id` a UUID or
absent, `principal_type` `user`, `roles` a string
array, `platform_admin` a boolean, no other keys). An engine that gives no
answer (it is restarting, or a name lookup got lost) is asked again for up
to 12 seconds; any other answer fails the token request at once: a token is
never issued with an empty or forged claim set. The lookup of a service account
secret works the same way. The web client fetches a fresh token before
expiry and after `POST /api/v1/session/switch-tenant`. Public BetterAuth
endpoints include `/auth/sign-in/email`, `/auth/get-session`,
`/auth/token`, `/auth/sign-out` and `/auth/jwks`.

## Service accounts

`POST /auth/service-account/token` (`src/service-account.ts`) exchanges the
secret of a [service account](adr/0014-service-account-scopes.md) for a token
of 15 minutes. It takes `client_id` and `client_secret` as JSON or as a form.
The sidecar hashes the secret (SHA-256) and sends the account id and the hash
to the engine's `POST /internal/v1/service-account-claims`. The engine answers
with the subject and the claims (`tenant_id`, `principal_type: "service"`,
`secret_id`, `platform_admin: false`), or with 404 for every reason to refuse.

- Every refusal is the same `401 invalid_client`, so the answer doesn't tell
  whether an account exists. `503` means that the engine could not be asked.
- The secret is never logged, and it is not sent to the engine.
- The endpoint counts its attempts itself (`attempt-limit.ts`) in the table of
  BetterAuth's limiter, which is off for this path: tokens per account, refused
  requests per client address.
- The token has no scopes. The API reads the account, the secret and the scopes
  for every request, so revoking and disabling work at once.
- The account's identity user has no password and an address under
  `service-accounts.invalid`. The engine refuses `token-claims` for it, so
  `GET /auth/token` can never issue a token for an account.

## Database

- The sidecar's tables live in their own database on the same Postgres
  instance: `<main database>_identity` (`justerp_identity` in development),
  or `IDENTITY_DATABASE_URL` ([ADR 0012](adr/0012-identity-database.md)).
  Tables `identity.user`, `session`, `account`, `verification`, `jwks` and
  `rate_limit` (uuid ids, snake_case columns) come from
  `db/identity/migrations/0001_identity.sql`, which `erp db migrate` applies
  after the main migrations (creating the database when it is missing,
  with its own migration ledger); `erp db reset` resets both. The sidecar
  never migrates at runtime.
- The sidecar connects only to that database, as `erp_auth`
  (`AUTH_DATABASE_URL`): `CONNECT` on the identity database (revoked from
  `PUBLIC`) and DML on its identity tables only. It is the one login role and
  grant set the project keeps, an explicit exception to epic #364. The
  local-dev password is `postgres`; deployments create the role first with
  their own. The sidecar keeps one connection open (`src/database.ts`), so
  the first request after a quiet spell doesn't wait for a new one. Platform
  migration `0005_privileges.sql` revokes
  `PUBLIC`'s `CONNECT` on the main database, so `erp_auth` cannot open it.
- No backend component (engine, worker, platform, cli) connects to the
  identity database at run time; only `erp db migrate` / `reset` and the
  test helpers do. The engine reads and changes identity data through the
  sidecar's [internal API](#internal-admin-api) (`erp_core.identity`'s
  `IdentityDirectory`: user by id, lookup by ids or email, active sessions,
  revocation); see [Users and invitations](api/users.md).
- `core."user".id` and `core.service_account.auth_user_id` hold the
  sidecar's user ids, without a foreign key across databases: the kernel
  write hook `erp_core.kernel.access_guards.require_identity_user` refuses
  a `core."user"` insert whose id the directory does not know, or that
  belongs to a service account; `require_account_identity` does the same for
  service accounts. Nothing cascades: deleting a user here
  leaves its kernel rows, which stay until someone removes them.
- Tests and seeds create users without the sidecar. pgTAP runs on the main
  database only and inserts `core."user"` rows directly. Python tests use
  `erp_core.testing.create_identity_user(conn, user_id, email,
email_verified=False)` and `delete_identity_user`, which write the
  identity database; the erp-core pytest plugin installs
  `erp_core.testing.identity.DatabaseIdentityDirectory`, the same contract
  as the sidecar client straight on that database.

## Schema drift and adding a BetterAuth plugin

`tests/schema-drift.test.ts` compares the tables BetterAuth expects for the
sidecar's real options with the columns created by
`db/identity/migrations/0001_identity.sql`.
A plugin or field added without a migration fails there, not in
production. To add a plugin (two-factor and passkeys are planned, #133):

1. Enable it in `src/auth.ts` and map any new tables or fields to
   snake_case in `src/schema.ts`.
2. Print the SQL BetterAuth would run, against an empty scratch database:

   ```bash
   cd apps/auth
   SCHEMA_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:55433/scratch \
     node scripts/generate-schema.ts
   ```

3. Put the new tables and columns in a **new** identity migration under
   `db/identity/migrations/` (never edit released migrations), with grants
   to `erp_auth` only.
4. Point the drift test at the new migration as well and run
   `pnpm --filter @justerp/auth test`.

## Listeners and hardening

- **Public listener** (`AUTH_HOST:AUTH_PORT`, default `127.0.0.1:8001`)
  serves only `/health` and `/auth/*`; anything under `/internal` is 404
  there. The web origin's proxy forwards `/auth/` to it.
- **Internal listener** (`AUTH_INTERNAL_HOST:AUTH_INTERNAL_PORT`, default
  `127.0.0.1:8002`) serves only `/health` and `/internal/v1/*`. It is
  never published or proxied; the engine reaches it at
  `AUTH_INTERNAL_URL`. In docker-compose neither port is published: `web`
  reaches 8001, `api`, `worker` and `migrate` reach 8002 on the compose
  network, and the sidecar reaches the API's internal listener at
  `http://api:8003`. Compose
  binds `0.0.0.0`, gives the network a fixed subnet
  (`JUSTERP_COMPOSE_SUBNET`, default `172.29.27.0/24`) and `web` a fixed
  address (`JUSTERP_WEB_ADDRESS`, default `172.29.27.10`), and trusts only
  that address. Never trust the whole subnet: the Docker gateway in it is
  where browsers arrive from behind Docker Desktop or the userland proxy,
  so a spoofed `X-Forwarded-For` would be believed again. The compose file
  `erp build` generates does the same.
- **Path hardening:** a request whose raw path holds `.` or `..`
  segments, `%2e`, `%2f`, `%5c`, `%00` or `\` is refused with 400 on both
  listeners, so encoded traversal cannot reach another route.
- **Trusted proxies:** `X-Forwarded-For` is believed only from a peer in
  `AUTH_TRUSTED_PROXIES` (addresses or IPv4 CIDRs, empty by default);
  otherwise the sidecar replaces it with the socket address, so a spoofed
  header cannot dodge the sign-in rate limit. The reverse proxy in front
  of the sidecar must be listed. Branch stacks (the orchestration harness)
  run every browser on one machine behind the local Vite proxy, so all
  sign-ins share the address `127.0.0.1`; they raise
  `AUTH_SIGN_IN_RATE_LIMIT` to 1000, as CI does.

## Profile flows

- **Password change** needs the current password and signs out the
  user's other devices.
- **Email change** is two-step: the current address gets a confirmation
  mail naming the new address; following it sends a verification link to
  the new address; following that changes the email.
- **Sign out everywhere** (`POST /api/v1/profile/sign-out-everywhere`)
  revokes every session through the internal API.

## Internal admin API

The engine (the API, the worker and the `erp` CLI) calls `/internal/v1`
server to server on the internal listener: user administration through
`apps/api/src/erp_api/auth_admin.py` (tests inject a fake with
`set_admin_client`), reads through `erp_core.identity.SidecarIdentityDirectory`
(tests use `DatabaseIdentityDirectory`). Both share one
`erp_core.identity.SidecarClient` (one connection pool). Every call needs
`Authorization: Bearer <AUTH_INTERNAL_SECRET>`; the API is refused while
the secret is unset, and the web proxies never route it to browsers.

| Endpoint                             | Purpose                                                                                      |
| ------------------------------------ | -------------------------------------------------------------------------------------------- |
| `GET /config`                        | Sign-up and email-verification settings (invitation gate)                                    |
| `POST /invitations`                  | Mail a fresh link to a new or passwordless user (409 has a password, 503 no SMTP)            |
| `POST /users`                        | Create a user without mail                                                                   |
| `POST /users/lookup`                 | `{"ids": [...]}` (at most 1000) or `{"email": "..."}` (case-insensitive): `{"users": [...]}` |
| `GET`, `PATCH`, `DELETE /users/{id}` | Read, update (email, password) and delete a user                                             |
| `GET /users/{id}/sessions`           | The user's active sessions, newest first, never the token: `{"sessions": [...]}`             |
| `POST /users/{id}/recovery`          | Send a password-recovery email                                                               |
| `POST /users/{id}/revoke-sessions`   | Revoke every session of the user                                                             |
| `DELETE /users/{id}/invitation`      | End the user's unused set-password (invitation) link                                         |

`POST /users` takes an optional `id` (a UUID the caller chooses). A caller
that got no answer sends the same request again: if the first one arrived,
the answer is 200 with that user instead of 201, and 503 `user_pending`
while it is still being made. `erp tenant create` does this for up to a
minute, and deletes that id when it gives up. A 409 means that somebody else
has the address (`user_exists`) or the id (`id_taken`).

Invitation mail links to `/accept-invitation?token=…`, recovery mail to
`/reset-password?token=…`, both on `AUTH_WEB_URL`. The invitation token
(stored as the verification `invitation:<token>`, value = the user id,
single use, 7 days) is redeemed by the public endpoint
`POST /auth/invitation/set-password` with `{token, newPassword}` only
(`src/invitation.ts`): the sidecar resolves the user from the token,
sets the password, marks the address verified, ends any other session
and sets a new session cookie. The address never travels in the link or
the request. A wrong, reused or expired token gets 400. Recovery tokens
(`reset-password:<token>`) cannot be used there, nor invitation tokens
on `/auth/reset-password`.

## Environment

| Variable                                                 | Meaning                                                                                                                |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| `AUTH_HOST`, `AUTH_PORT`                                 | Public listener (default `127.0.0.1:8001`)                                                                             |
| `AUTH_INTERNAL_HOST`, `AUTH_INTERNAL_PORT`               | Internal listener (default `127.0.0.1:8002`); keep it private                                                          |
| `AUTH_TRUSTED_PROXIES`                                   | Peers whose `X-Forwarded-For` is believed (addresses or IPv4 CIDRs, comma-separated)                                   |
| `AUTH_DATABASE_URL`                                      | Identity database URL with the `erp_auth` role (`.../justerp_identity`)                                                |
| `ENGINE_INTERNAL_URL`                                    | The API's internal listener for `/internal/v1/token-claims` (required once the secret is set)                          |
| `AUTH_PUBLIC_URL`                                        | Web origin the browser reaches `/auth/` on                                                                             |
| `AUTH_WEB_URL`                                           | Where links in mail land (defaults to `AUTH_PUBLIC_URL`)                                                               |
| `AUTH_TRUSTED_ORIGINS`                                   | Extra allowed origins, comma-separated                                                                                 |
| `AUTH_SECRET`                                            | BetterAuth secret (required)                                                                                           |
| `AUTH_INTERNAL_SECRET`                                   | Bearer for both internal APIs; also set on the API, worker and CLI                                                     |
| `AUTH_SIGNUP_ENABLED`, `AUTH_REQUIRE_EMAIL_VERIFICATION` | Public sign-up (default false), email verification (default true)                                                      |
| `AUTH_SIGN_IN_RATE_LIMIT`                                | Sign-in attempts per client address per minute (default 10), shared by replicas                                        |
| `AUTH_SERVICE_TOKEN_RATE_LIMIT`                          | Tokens per service account, and refused token requests per client address, per minute (default 30), shared by replicas |
| `JWT_ISS`, `JWT_AUD`                                     | Issuer and audience; `JWT_ISS` must match the API's value                                                              |
| `JUSTERP_SMTP_*`                                         | Mail relay, shared with notifications                                                                                  |

Engine side: `AUTH_INTERNAL_URL` (default `http://127.0.0.1:8002`, where
the API, the worker, the `erp` CLI (`erp tenant create --auth-internal-url`),
the pilot seed and `test-user.sh` reach the internal listener),
`AUTH_INTERNAL_SECRET`, `JWT_JWKS_URL`, and `IDENTITY_DATABASE_URL` for
`erp db migrate` / `reset` only (default: `DATABASE_URL`'s database name
plus `_identity`). Browser side: `VITE_AUTH_URL` (dev proxy target, the
public listener). The live Playwright project also reads `AUTH_URL` as the
public sidecar base.
