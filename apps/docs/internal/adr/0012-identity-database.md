# ADR-0012: identity data in its own database

- Date: 2026-12-22
- Status: accepted
- Deciders: maintainer
- Supersedes: none
- Superseded by: none

## Context

The BetterAuth sign-in service (`apps/auth`,
[§15.1](/root/ARCHITECTURE#151-authentication)) owns identity: users,
sessions, credentials, verification tokens, signing keys and its sign-in
rate limit. Until issue #362 these tables lived in schema `identity` of the
main database. The sidecar connected as its own login `erp_auth`, and the
engine read identity rows through security-definer functions
(`core.token_claims`, `core.find_auth_user_id_by_email`,
`core.list_tenant_users`, `core.list_user_sessions`,
`core.revoke_user_sessions`, `core.check_invitation_acceptance`,
`notifications.recipient_email`). `core."user"` and
`core.service_account` had foreign keys to `identity."user"`.

Epic #364 makes Postgres plain storage: every rule, guard and role
separation lives in the Python backend, migrations hold no roles, grants or
functions, and the API, the worker and the CLI share one application role
(part 1 of #362). Two things did not fit that model: the security-definer
functions, which existed only because the engine role could not read
`identity.*`, and the sidecar's separate role, which would have had to see
the whole main database once per-component grants were gone.

## Decision

1. **Identity data lives in its own database** on the same Postgres
   instance: `<main database>_identity` by default (`justerp` ->
   `justerp_identity`), or `IDENTITY_DATABASE_URL`. Its migrations are
   `db/identity/migrations`, with their own ledger; `erp db migrate`
   applies the main migrations, then creates the identity database when it
   is missing and migrates it. `erp db reset` resets both. Tenancy, roles,
   memberships and invitations stay `core.*` data in the main database.
2. **Only the sign-in service connects to it at run time.** No backend
   service (API, worker, CLI commands other than `erp db migrate` / `reset`)
   opens a connection to the identity database; the test helpers in
   `erp_core.testing.identity` are the one other exception.
3. **The sign-in service keeps its own login, `erp_auth`, restricted to the
   identity database.** The identity migration creates it when missing,
   revokes `CONNECT` on the identity database from `PUBLIC`, grants it to
   `erp_auth`, and grants `erp_auth` DML on the identity tables only. This
   is the one role and the one set of grants the project keeps: an explicit
   exception to epic #364's "no roles or grants in migrations", because the
   sign-in service is a separate program holding password hashes and
   signing keys, and a database login is the boundary it runs behind.
   The main database's migration `0071_main_database_connect.sql` revokes
   `PUBLIC`'s `CONNECT` there too and grants it to the application role, so
   `erp_auth` cannot open the main database.
4. **The engine reaches sign-in data only through the sidecar's internal
   API**, `AUTH_INTERNAL_URL` + `/internal/v1` (the `IdentityDirectory` in
   `erp_core.identity`): `GET /users/{id}`, `POST /users/lookup` (by ids or
   by email, case-insensitive), `GET /users/{id}/sessions` (active sessions,
   newest first, never the token) and `POST /users/{id}/revoke-sessions`,
   next to the existing user administration endpoints.
5. **The sidecar gets token claims only from the engine's internal
   endpoint**, `GET /internal/v1/token-claims/{user_id}` on the API's
   internal listener (`ENGINE_INTERNAL_PORT`, its own port, never the
   public one; the sidecar's `ENGINE_INTERNAL_URL`), built by
   `erp_core.kernel.claims`. The sidecar checks the answer's shape strictly.
   A failed call or a malformed answer fails the token; it never yields an
   empty claim set.
6. **Both directions authenticate with the shared `AUTH_INTERNAL_SECRET`**
   (bearer, compared in constant time, refused while unset). Neither
   internal API is routed to browsers.
7. **The link from `core."user"` to the identity user is checked in
   code**, a kernel write hook that asks the directory whether the id exists
   before the insert, instead of a foreign key across databases.
   `core.service_account.auth_user_id` is not checked: nothing writes it
   yet, and its writer adds the same hook. Nothing cascades across the
   databases (formerly `ON DELETE CASCADE`): deleting a user in the sidecar
   leaves its kernel rows, and the engine has no user deletion that would
   need one. Kernel rows are removed explicitly.

## Alternatives considered

- **Keep `identity` as a schema of the main database, with the sidecar on
  the application role:** rejected. The sign-in service would see every
  tenant's business data, and the engine would see password hashes and
  signing keys.
- **Keep the schema and `erp_auth` with grants on `identity.*` only:**
  rejected. It needs per-role grants and security-definer functions in the
  main database, which epic #364 removes, and every new table would need a
  grant review again.
- **A separate Postgres instance for identity:** rejected for now. A second
  server to run, back up and upgrade on every self-hosted install
  ([§9.15](/root/ARCHITECTURE#915-delivery-models-self-hosted-and-the-hosted-service)), for isolation a separate
  database with its own login already gives. Pointing
  `IDENTITY_DATABASE_URL` and `AUTH_DATABASE_URL` at another host remains
  possible.
- **Let the engine read the identity database directly (no internal API):**
  rejected. It would hand the application role the sign-in secrets and
  bind the engine to BetterAuth's table layout.

## Consequences

- Rules the SQL functions held are Python now, each with a test that fails
  when the rule is removed: the tenant user directory
  (`erp_core.kernel.directory`), invitation acceptance checks
  (`erp_core.kernel.invitations`), recipient addresses for notifications and
  the token claims (`erp_core.kernel.claims`).
- The API, the worker and the `erp` CLI need `AUTH_INTERNAL_URL` and
  `AUTH_INTERNAL_SECRET`; the API needs `ENGINE_INTERNAL_PORT` (one
  worker process per address, because the listener lives in the API
  process); the sidecar needs `ENGINE_INTERNAL_URL` and
  `AUTH_DATABASE_URL` on the identity database. Sign-in depends on the API
  being up (claims), and user lookups depend on the sidecar.
- The `core."user"` -> identity link is no longer enforced by Postgres:
  rows written by raw SQL outside the engine can point at unknown users,
  and kernel rows outlive an identity user deleted in the sidecar.
  The single write path (#356) is what keeps the invariant.
- Backups and restores cover two databases, taken together.
- Pre-release: the old `identity` schema of the main database is dropped
  from the migrations, not migrated; existing databases are recreated.

## Open questions

- Whether the identity database moves to its own instance for dedicated
  tenant tiers (§27 still lists the dedicated-tier trigger as open).
