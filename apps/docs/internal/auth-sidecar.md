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

| Path                               | Purpose                                                                                     |
| ---------------------------------- | ------------------------------------------------------------------------------------------- |
| `src/main.ts`                      | Entry point: Postgres pool as `erp_auth` with `identity` on the search path, mailer, server |
| `src/config.ts`                    | The only reader of `process.env`; missing required values fail at startup                   |
| `src/auth.ts`                      | BetterAuth options (rate limit), the JWT plugin, claims from `core.token_claims`            |
| `src/schema.ts`                    | Table and snake_case column mapping onto the `identity` schema                              |
| `src/server.ts`                    | HTTP server: public `/auth/*`, internal `/internal/v1/*`, `GET /health`                     |
| `src/internal.ts`                  | Engine-only admin API                                                                       |
| `src/mailer.ts`                    | Invitation, verification and recovery mail over the `JUSTERP_SMTP_*` relay                  |
| `scripts/generate-schema.ts`       | Prints the SQL BetterAuth would create for the current options                              |
| `tests/schema-drift.test.ts`       | Fails when BetterAuth's expected schema and the platform migration differ                   |
| `tests/sidecar.test.ts`, `helpers` | End-to-end tests over BetterAuth's in-memory adapter (no database)                          |
| `Dockerfile`                       | Node 22 image, build context is the repository root                                         |

TypeScript runs directly through Node 22 type stripping: there is no build
step, so relative imports carry their `.ts` extension.

## Running it

After `supabase start` (the local Postgres until #328) and
`supabase migration up --local`:

```bash
set -a; . ./.env; set +a
pnpm --filter @justerp/auth dev    # watch mode on AUTH_PORT (8001)
curl -s http://127.0.0.1:8001/health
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
  migration `supabase/migrations/0069_identity.sql`. The sidecar never
  migrates at runtime.
- The sidecar connects as `erp_auth`: grants on `identity.*` and execute
  on `core.token_claims` only. The local-dev password is `postgres`;
  deployments set their own.
- `erp_engine` has no grants on `identity.*`. Kernel code reads and
  changes identity data only through security-definer helpers
  (`core.find_auth_user_id_by_email`, `core.list_tenant_users`,
  `core.list_user_sessions`, `core.revoke_user_sessions`,
  `core.accept_invitation`); see [Users and invitations](api/users.md).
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
   SCHEMA_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/scratch \
     node scripts/generate-schema.ts
   ```

3. Put the new tables and columns in a **new** platform migration under
   `supabase/migrations/` (never edit released migrations), with grants to
   `erp_auth` and none to `erp_engine`.
4. Point the drift test at the new migration as well and run
   `pnpm --filter @justerp/auth test`.

## Internal admin API

The engine calls `/internal/v1` server to server
(`apps/api/src/erp_api/auth_admin.py`; tests inject a fake with
`set_admin_client`). Every call needs `Authorization: Bearer
<AUTH_INTERNAL_SECRET>`; the API is refused while the secret is unset, and
the web proxies never route it to browsers.

| Endpoint                             | Purpose                                                       |
| ------------------------------------ | ------------------------------------------------------------- |
| `GET /config`                        | Sign-up and email-verification settings (invitation gate)     |
| `POST /invitations`                  | Provision a user and mail the set-password link (503 no SMTP) |
| `POST /users`                        | Create a user without mail                                    |
| `GET`, `PATCH`, `DELETE /users/{id}` | Read, update (email, password) and delete a user              |
| `POST /users/{id}/recovery`          | Send a password-recovery email                                |
| `POST /users/{id}/revoke-sessions`   | Revoke every session of the user                              |

Invitation mail links to `/accept-invitation?token=…`, recovery mail to
`/reset-password?token=…`, both on `AUTH_WEB_URL`.

## Environment

| Variable                                                 | Meaning                                                                         |
| -------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `AUTH_PORT`                                              | Listen port (default 8001)                                                      |
| `AUTH_DATABASE_URL`                                      | Postgres URL with the `erp_auth` role                                           |
| `AUTH_PUBLIC_URL`                                        | Web origin the browser reaches `/auth/` on                                      |
| `AUTH_WEB_URL`                                           | Where links in mail land (defaults to `AUTH_PUBLIC_URL`)                        |
| `AUTH_TRUSTED_ORIGINS`                                   | Extra allowed origins, comma-separated                                          |
| `AUTH_SECRET`                                            | BetterAuth secret (required)                                                    |
| `AUTH_INTERNAL_SECRET`                                   | Bearer for `/internal/v1`; also set on the API and CLI                          |
| `AUTH_SIGNUP_ENABLED`, `AUTH_REQUIRE_EMAIL_VERIFICATION` | Public sign-up (default false), email verification (default true)               |
| `AUTH_SIGN_IN_RATE_LIMIT`                                | Sign-in attempts per client address per minute (default 10), shared by replicas |
| `JWT_ISS`, `JWT_AUD`                                     | Issuer and audience; `JWT_ISS` must match the API's value                       |
| `JUSTERP_SMTP_*`                                         | Mail relay, shared with notifications                                           |

Engine side: `AUTH_URL` (where the API and `erp tenant create` reach the
sidecar), `AUTH_INTERNAL_SECRET`, `JWT_JWKS_URL`. Browser side:
`VITE_AUTH_URL` (dev proxy target).
