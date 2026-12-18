---
title: "Platform API"
---

# Platform API (`ARCHITECTURE.md` §15.1, §9.7)

The operator surface for deployments: tenants, database-level module
install/upgrade/uninstall as background jobs, and per-tenant
enable/disable. Implementation lives in `apps/api/src/erp_api/platform.py`;
the shared engine (dependency closure, migration + metadata-sync runner,
tenant enable plans) lives in `packages/erp-core/src/erp_core/platform/`
so the `erp` CLI and the API cannot diverge. The operator guide is
_Operating through the platform API_ (`deployment/platform-api` in the public docs).

## Auth

A dedicated dependency (`require_platform_admin`) verifies the bearer
token and requires the `platform_admin` claim — it refuses everything else
with 403, including Tenant Admins. Unlike the tenant request context it
accepts operator tokens **without** a `tenant_id` claim (a fresh
deployment has no tenants for the operator to belong to); the tenant field
is a `""` placeholder that is never used for data access.

## Database access: owner connections, never tenant transactions

Platform routes never open a tenant transaction and never read business
tables. They use owner-level connections (`DATABASE_URL`, like the CLI)
because global tables such as `core.tenant` are invisible to engine
sessions scoped to one tenant. Consequences, all covered by
`apps/api/tests/test_platform.py`:

- Tenant admins get 403 on every platform route (guard runs before any
  lookup: even a random job id is 403, not 404).
- A platform token against a tenant route (`/api/v1/modules`) is rejected
  by the membership check before any data — the flag grants no tenant
  access.
- Responses carry only platform-level facts. Tenant user emails never
  appear (the create response echoes only the request-supplied admin email
  plus the one-time password); per-tenant configuration is limited to
  enabled-module names and counts.
- The internal secret `AUTH_INTERNAL_SECRET` travels only as a bearer
  header to the auth sidecar's internal listener (`AUTH_INTERNAL_URL`)
  and never appears in a response or a log. Generated tenant passwords are
  returned once in the create response and never stored or logged.

## Endpoints

```http
GET  /api/v1/platform/health
GET  /api/v1/platform/tenants
POST /api/v1/platform/tenants                       # 201, one-time admin password
GET  /api/v1/platform/tenants/{slug}
POST /api/v1/platform/tenants/{slug}/modules/{module}/enable    # {"preview": true}
POST /api/v1/platform/tenants/{slug}/modules/{module}/disable   # {"preview": true, "force": true}
GET  /api/v1/platform/modules                       # available vs installed + tenant counts
POST /api/v1/platform/modules/{name}/install        # ?preview=true plans, else 202 + job
POST /api/v1/platform/modules/{name}/upgrade        # same
POST /api/v1/platform/modules/{name}/uninstall      # ?preview=true; {"confirm": "<name>"}
GET  /api/v1/platform/jobs/{id}
```

Install/upgrade previews return the dependency-ordered closure with pending
migration counts per module and write nothing. Uninstall previews return
installed dependents plus enabled-tenant slugs and require `confirm`
naming the module; `purge: true` (destroying tables) is refused — this
slice deliberately offers no data-destroying step. `core` cannot be
uninstalled. Module names are whitelisted (`^[a-z][a-z0-9_]*$`, must be a
discovered manifest) before reaching the filesystem or SQL.

## Job model (`core.platform_job`, migration `0038`)

One row per operation is the job record, the progress report, the safe log,
and the audit trail (`requested_by`, timestamps, operation, result):

- `operation` in `install | upgrade | uninstall`, `module`, `state` in
  `queued | running | succeeded | failed`.
- `progress` (JSON): `step` (`verify | migrate | sync | done`, ...),
  `modules_total/done`, `migrations_total/done`, `detail` — updated
  stepwise so polling sees the run move.
- `log` (text): safe one-line entries, never secrets. `error`: the failure
  reason (truncated), also safe.
- Only platform code (the platform component in
  `erp_core.data.components`) touches the table; no tenant route reads
  it, so tenant admins cannot see platform jobs. Postgres grants no longer
  separate the two (issue #362): the engine's declaration does not exclude
  the table yet, so the boundary is the code, checked by review.

## Safety rules

- **One module operation at a time.** `POST` refuses with 409 when a job
  is `queued`/`running`, and the runner takes `pg_try_advisory_lock` on
  `PLATFORM_MODULE_LOCK_KEY` (939408 — distinct from the migration ledger
  lock and the scheduler leadership key) so two API workers or a racing
  CLI cannot double-apply.
- **Crash mid-migration is explicit.** Each migration file applies in its
  own transaction with its ledger row; on failure the job row goes
  `failed` with the reason and the module is marked `to_upgrade`, so the
  half-installed state says so and a re-run resumes idempotently.
- **Uninstall keeps data.** The runner flips every tenant's
  `tenant_module` row to `disabled` and marks `installed_module`
  `to_remove` (hidden from navigation, which only lists `installed`).
  No DDL runs; re-enabling restores access.
- **Rate limiting** is not yet applied to platform routes (operator-only,
  low-frequency); tenant rate-limit buckets keyed on the verified tenant
  do not fit tenant-less operator tokens. Follow-up work should add a
  principal-keyed bucket here.

## CLI sharing

`erp modules install|upgrade` keeps its direct database path (it must work
when the API is down) but delegates its engine to
`erp_core.platform.modules.ensure_modules` — the same function the job
runner calls per module. Covered by `tools/erp-cli/tests/test_modules_db.py`.
Tenant creation and per-tenant enable/disable in the CLI predate the shared
tenant planners (`erp_core.platform.tenants`); converging them is
follow-up work.
