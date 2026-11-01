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
  UPDATE/DELETE through the engine role).
- Tenant isolation on every flow action (another tenant reads as 404).

## Creating the fixture tenant

Pytest imports `apps/api/tests/pilot_fixture.py` (helpers only; each
`test_pilot_*.py` defines its own per-test `pilot` fixture so masters
stay isolated). The live stack uses the same steps through
`apps/api/tests/pilot_seed.py`, which prints nothing secret:

```bash
set -a; . ./.stack.env; set +a
export PILOT_PASSWORD='…'  # one password for every pilot user, never logged
uv run python apps/api/tests/pilot_seed.py --slug pilot-live-xyz --out /tmp/pilot.json
```

The summary JSON carries only non-secret ids (slug, tenant id, user
emails, master and warehouse ids). Flow users hold the stock-role
composition the permission matrix needs (for example Sales User plus
Stock User); Stock User and Director stay single-role for the negative
cases.

## Running the flows

Pytest (private stack, hermetic JWTs):

```bash
set -a; . ./.stack.env; set +a
uv run pytest -m db apps/api/tests/test_pilot_quote_to_delivery.py \
  apps/api/tests/test_pilot_purchase_to_receipt.py \
  apps/api/tests/test_pilot_combined.py -q
```

Live Playwright (real API, database and UI, no mocks):

```bash
export PILOT_PASSWORD='…'  # one password for every pilot user, never logged
pnpm test:e2e:live  # ports default to 5258/5958; override with PLAYWRIGHT_PORT / PLAYWRIGHT_API_PORT
```

The config, global setup and spec helpers share one `stackEnv()`
fallback (`apps/web/e2e-live/stack-env.ts`): `process.env` first,
then the ticket's `.stack.env` / `.stack-demo.env` files, so the
one-liner works from a clean shell without sourcing anything (values
are never printed or logged). Sourcing `.stack.env` first still works
and takes precedence.

The live project (`apps/web/playwright.live.config.ts`,
`apps/web/e2e-live/`) starts the API and the web dev server on the
ticket's own ports against the ticket's own Supabase stack (never the
shared dev database), uses one worker with unique names per run, and
skips cleanly when the stack environment is absent. Creation and the
approval buttons go through the UI; `submit`, `make-order`,
`make-delivery` and `make-receipt` go through the real HTTP API because
the generic form has no Submit/Cancel buttons and no module contributes
the conversion panels yet (follow-up below).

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

Two known gaps are follow-ups, not test weaknesses: the generic form
shows no Submit/Cancel for submittable documents (quote and purchase
specs submit through the API and verify in the UI), and `Bin` rows omit
their link fields through the generic resource API (specs read stock
through `GET /api/v1/inventory/stock`, the supported balance route).
