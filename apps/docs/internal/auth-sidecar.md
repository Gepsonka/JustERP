---
title: "Auth sidecar"
---

# Auth sidecar (`ARCHITECTURE.md` §15.1)

Identity is served by a small Node service, `apps/auth` (pnpm package
`@justerp/auth`), built on [BetterAuth](https://www.better-auth.com/)
1.7.25. It owns email and password sign-in, sessions, email verification,
password reset, sign-in rate limiting and access-token issuance. Tenancy,
roles, memberships and invitations stay in the kernel (`core.*`); the
BetterAuth organization plugin is not used.

## Layout

| Path                               | Purpose                                                                                      |
| ---------------------------------- | -------------------------------------------------------------------------------------------- |
| `src/main.ts`                      | Entry point: Postgres pool as `erp_auth` with `identity` on the search path, mailer, server  |
| `src/config.ts`                    | The only reader of `process.env`; missing required values fail at startup                    |
| `src/auth.ts`                      | BetterAuth options (rate limit), the JWT plugin, claims from `core.token_claims`             |
| `src/schema.ts`                    | Table and snake_case column mapping onto the `identity` schema                               |
| `src/server.ts`                    | Two HTTP listeners: public (`/auth/*`, `/health`) and internal (`/internal/v1/*`, `/health`) |
| `src/internal.ts`                  | Engine-only admin API                                                                        |
| `src/mailer.ts`                    | Invitation, verification and recovery mail over the `JUSTERP_SMTP_*` relay                   |
| `scripts/generate-schema.ts`       | Prints the SQL BetterAuth would create for the current options                               |
| `tests/schema-drift.test.ts`       | Fails when BetterAuth's expected schema and the platform migration differ                    |
| `tests/sidecar.test.ts`, `helpers` | End-to-end tests over BetterAuth's in-memory adapter (no database)                           |
| `Dockerfile`                       | Node 22 image, build context is the repository root                                          |

TypeScript runs directly through Node 22 type stripping: there is no build
step, so relative imports carry their `.ts` extension.

## Running it

After `docker compose up -d --wait db` (plain Postgres 17) and
`uv run erp db migrate`:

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
with `JWT_JWKS_URL`, `JWT_ISS` and `JWT_AUD`. The payload comes from the
SQL function `core.token_claims(p_user_id uuid) returns jsonb` (`tenant_id`,
`principal_type`, `roles` or `scopes`, `platform_admin`, `email`), the
single place claims are built. The web client fetches a fresh token before
expiry and after `POST /api/v1/session/switch-tenant`. Public BetterAuth
endpoints include `/auth/sign-in/email`, `/auth/get-session`,
`/auth/token`, `/auth/sign-out` and `/auth/jwks`.

## Database

- Tables `identity.user`, `session`, `account`, `verification`, `jwks` and
  `rate_limit` (uuid ids, snake_case columns) come from the platform
  migration `db/migrations/0069_identity.sql`. The sidecar never
  migrates at runtime.
- The sidecar connects as `erp_auth`: grants on `identity.*` and execute
  on `core.token_claims` only. The local-dev password is `postgres`;
  deployments set their own.
- No backend component (engine, worker, platform, cli) may reach
  `identity.*`: `erp_core.data.components` refuses it at run time and
  `tools/ci/check_component_tables.py` in CI. Kernel code reads and
  changes identity data only through security-definer helpers
  (`core.find_auth_user_id_by_email`, `core.list_tenant_users`,
  `core.list_user_sessions`, `core.revoke_user_sessions`,
  `core.check_invitation_acceptance`); see [Users and invitations](api/users.md).
- Tests and seeds create users without the sidecar: pgTAP uses the
  owner-only `identity.provision_user(id, email, email_verified)`, Python
  tests use `erp_core.testing.create_identity_user(conn, user_id, email,
email_verified=False)` and `delete_identity_user`.

## Schema drift and adding a BetterAuth plugin

`tests/schema-drift.test.ts` compares the tables BetterAuth expects for the
sidecar's real options with the columns created by `0069_identity.sql`.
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

3. Put the new tables and columns in a **new** platform migration under
   `db/migrations/` (never edit released migrations), with grants to
   `erp_auth` only.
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
  reaches 8001 and `api` reaches 8002 on the compose network. Compose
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

The engine calls `/internal/v1` server to server on the internal listener
(`apps/api/src/erp_api/auth_admin.py`; tests inject a fake with
`set_admin_client`). Every call needs `Authorization: Bearer
<AUTH_INTERNAL_SECRET>`; the API is refused while the secret is unset, and
the web proxies never route it to browsers.

| Endpoint                             | Purpose                                                                           |
| ------------------------------------ | --------------------------------------------------------------------------------- |
| `GET /config`                        | Sign-up and email-verification settings (invitation gate)                         |
| `POST /invitations`                  | Mail a fresh link to a new or passwordless user (409 has a password, 503 no SMTP) |
| `POST /users`                        | Create a user without mail                                                        |
| `GET`, `PATCH`, `DELETE /users/{id}` | Read, update (email, password) and delete a user                                  |
| `POST /users/{id}/recovery`          | Send a password-recovery email                                                    |
| `POST /users/{id}/revoke-sessions`   | Revoke every session of the user                                                  |
| `DELETE /users/{id}/invitation`      | End the user's unused set-password (invitation) link                              |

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

| Variable                                                 | Meaning                                                                              |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `AUTH_HOST`, `AUTH_PORT`                                 | Public listener (default `127.0.0.1:8001`)                                           |
| `AUTH_INTERNAL_HOST`, `AUTH_INTERNAL_PORT`               | Internal listener (default `127.0.0.1:8002`); keep it private                        |
| `AUTH_TRUSTED_PROXIES`                                   | Peers whose `X-Forwarded-For` is believed (addresses or IPv4 CIDRs, comma-separated) |
| `AUTH_DATABASE_URL`                                      | Postgres URL with the `erp_auth` role                                                |
| `AUTH_PUBLIC_URL`                                        | Web origin the browser reaches `/auth/` on                                           |
| `AUTH_WEB_URL`                                           | Where links in mail land (defaults to `AUTH_PUBLIC_URL`)                             |
| `AUTH_TRUSTED_ORIGINS`                                   | Extra allowed origins, comma-separated                                               |
| `AUTH_SECRET`                                            | BetterAuth secret (required)                                                         |
| `AUTH_INTERNAL_SECRET`                                   | Bearer for `/internal/v1`; also set on the API and CLI                               |
| `AUTH_SIGNUP_ENABLED`, `AUTH_REQUIRE_EMAIL_VERIFICATION` | Public sign-up (default false), email verification (default true)                    |
| `AUTH_SIGN_IN_RATE_LIMIT`                                | Sign-in attempts per client address per minute (default 10), shared by replicas      |
| `JWT_ISS`, `JWT_AUD`                                     | Issuer and audience; `JWT_ISS` must match the API's value                            |
| `JUSTERP_SMTP_*`                                         | Mail relay, shared with notifications                                                |

Engine side: `AUTH_INTERNAL_URL` (default `http://127.0.0.1:8002`, where
the API, `erp tenant create --auth-internal-url`, the pilot seed and
`test-user.sh` reach the internal listener), `AUTH_INTERNAL_SECRET`,
`JWT_JWKS_URL`. Browser side: `VITE_AUTH_URL` (dev proxy target, the
public listener). The live Playwright project also reads `AUTH_URL` as the
public sidecar base.
