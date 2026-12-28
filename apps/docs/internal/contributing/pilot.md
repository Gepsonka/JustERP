---
title: Pilot tenant (Phase 2 exit)
sidebar_position: 11
---

The Phase 2 exit criterion (`ARCHITECTURE.md` §26) is that quote to
delivery and purchase to receipt work end to end for a pilot tenant.
The pilot proves the supported setup paths, not raw SQL: the tenant
enables exactly `crm`, `masterdata`, `inventory`, `sales` and
`purchasing` through the activation service, users come from the Auth
admin API plus `core` rows, and master data is created through the real
HTTP API.

## What the pilot proves

- Strict enablement: exactly the five pilot modules (dependencies
  included, `on_install` hooks run — the `Main` warehouse and the
  `masterdata` reference data appear).
- Quote → order → delivery with server-side totals, the stock ledger
  and `Bin` reversals (`sales`, `inventory`).
- Purchase order approval (Purchase Manager up to the threshold,
  Director above it) → receipt → stock (`purchasing`, `inventory`,
  workflow engine).
- Combined buy-then-sell and the append-only ledger (no
  UPDATE/DELETE through the engine; kernel write hooks refuse them).
- Tenant isolation on every flow action (another tenant reads as 404).

## Creating the fixture tenant

Pytest imports `apps/api/tests/pilot_fixture.py` (shared `create`,
`transition`, `bin_qty`, `app_for_role` from `PILOT_ROLE_GRANTS`, and a
`pilot_tenant` context manager; each `test_pilot_*.py` defines a thin
per-test `pilot` fixture over it so masters stay isolated). The live
stack uses the same steps through `apps/api/tests/pilot_seed.py`,
which prints nothing secret. Bring up a stack the same way CI does: the
database, the platform migrations and the auth sidecar (identity users
are created through its internal API). Never print the secrets; mask
them if your CI echoes the environment:

```bash
docker compose up -d --wait db   # plain Postgres 17 on 127.0.0.1:55433
export DATABASE_URL="postgresql://postgres:postgres@127.0.0.1:55433/justerp"
# The sidecar's own database, which `erp db migrate` creates next to the main one.
export AUTH_DATABASE_URL="postgresql://erp_auth:postgres@127.0.0.1:55433/justerp_identity"
uv run erp db migrate
export AUTH_PORT=8001 AUTH_URL="http://127.0.0.1:8001" VITE_AUTH_URL="http://127.0.0.1:8001"
export AUTH_PUBLIC_URL="http://127.0.0.1:5258" AUTH_WEB_URL="http://127.0.0.1:5258"
export AUTH_SECRET="$(openssl rand -hex 32)" AUTH_INTERNAL_SECRET="$(openssl rand -hex 32)"
export JUSTERP_WEBHOOK_SECRET_KEY="$(openssl rand -base64 32 | tr '+/' '-_')"
export AUTH_SIGN_IN_RATE_LIMIT=1000  # every live spec signs in from one address
export JWT_JWKS_URL="http://127.0.0.1:8001/auth/jwks"
export JWT_ISS="http://127.0.0.1:8001/auth" JWT_AUD="authenticated"
pnpm --filter @justerp/auth start &  # waits on GET http://127.0.0.1:8001/health
```

The seed script refuses the shared development databases (`justerp`,
the `.env.example` default, and `justerp_dev`) unless
`PILOT_ALLOW_SHARED_STACK=1` is set: a throwaway compose `db` and the CI
runner are disposable, so export the flag there — never against a database that holds real
data, since seeding creates a tenant and eight identity users.

Seed one tenant (password via env only, never printed, logged or written):

```bash
export PILOT_PASSWORD='…'  # one password for every pilot user, never logged
PILOT_ALLOW_SHARED_STACK=1 uv run python apps/api/tests/pilot_seed.py --slug pilot-live-xyz --out /tmp/pilot.json
# delete it again (the Playwright global teardown does this automatically):
PILOT_ALLOW_SHARED_STACK=1 uv run python apps/api/tests/pilot_seed.py --slug pilot-live-xyz --cleanup
```

The summary JSON carries nothing secret (slug, tenant id, item names, user
emails, master and warehouse ids). Flow users hold the stock-role
composition the permission matrix needs (Sales Manager and Purchase
Manager carry Stock Manager, so they can cancel a posted delivery or
receipt; sellers and buyers carry Stock User, which suffices to post).
Stock User and Director stay single-role for the negative cases.

## Running the flows

Pytest (private stack, hermetic JWTs) runs in the shell the block
above exported into (in an orchestrated worktree the same variables
come from the ticket's `.stack.env`: `set -a; . ./.stack.env; set +a`):

```bash
uv run pytest -m db apps/api/tests/test_pilot_quote_to_delivery.py \
  apps/api/tests/test_pilot_purchase_to_receipt.py \
  apps/api/tests/test_pilot_combined.py -q
```

Live Playwright (real API, auth sidecar, database and UI, no mocks). It
needs `AUTH_URL` (the sidecar's public listener, for sign-in and tokens),
`AUTH_INTERNAL_URL` and `AUTH_INTERNAL_SECRET` (the seed's admin calls); `e2e-live/auth.spec.ts`
(invitation, recovery and profile mail flows) also needs `LIVE_SMTP_PORT`,
with the sidecar's `JUSTERP_SMTP_HOST=127.0.0.1`,
`JUSTERP_SMTP_PORT=$LIVE_SMTP_PORT` and `JUSTERP_SMTP_USE_STARTTLS=false`
pointing at the spec's in-process SMTP sink:

```bash
export PILOT_PASSWORD='…'  # one password for every pilot user, never logged
pnpm test:e2e:live  # ports default to 5258 (web) / 8158 (API); override with PLAYWRIGHT_PORT / PLAYWRIGHT_API_PORT
```

The config, global setup and spec helpers share one `stackEnv()`
fallback (`apps/web/e2e-live/stack-env.ts`): `process.env` first,
then the ticket's `.stack.env` / `.stack-demo.env` files, so the
one-liner works from a clean shell without sourcing anything (values
are never printed or logged). Sourcing `.stack.env` first still works
and takes precedence.

The live project (`apps/web/playwright.live.config.ts`,
`apps/web/e2e-live/`) starts the API and the web dev server on the
ticket's own ports against the ticket's own database and auth sidecar (never the
shared dev database), uses one worker with unique names per run, and
skips cleanly when the stack environment is absent. Creation, the
approval buttons and the submits go through the UI; `make-order`,
`make-delivery` and `make-receipt` go through the real HTTP API because
no module contributes the conversion panels.

## When a step fails, who owns it

| Failing step                                                             | Owning module                                   |
| ------------------------------------------------------------------------ | ----------------------------------------------- |
| Quotation totals, `make-order`, `make-delivery`, delivery stock posting  | `sales`                                         |
| Purchase order totals, approval routing, `make-receipt`, receipt posting | `purchasing`                                    |
| `Bin` balance, ledger rows, over-delivery/shortage refusals              | `inventory`                                     |
| Customer/supplier reads                                                  | `crm` / `purchasing` masters                    |
| UOM validation, currency rounding                                        | `masterdata`                                    |
| `Submit for Approval` / `Approve` transitions                            | workflow engine (`core`)                        |
| 403s on create/submit/cancel, cross-tenant 404s                          | permissions (`core`, module `permissions.yaml`) |

The no-negative-stock guarantee lives in the posting service, not in a
database constraint: concurrent delivery submits serialize and the loser
is refused with "balance would go negative" (the race tests pin
exactly one posting and an untouched ledger).
