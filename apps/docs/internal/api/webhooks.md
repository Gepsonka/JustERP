---
title: Outbound webhooks (operator notes)
---

Implementation notes for the webhook subsystem (issues #55, #222,
`ARCHITECTURE.md` §13.4). The feature is the optional `webhooks` module
now: install it (`erp modules install webhooks`) and enable it per tenant
before any of the below exists. Tenant-facing behaviour lives in the
[public admin guide](/administration/webhooks).

## Pieces

| Piece                                                                   | Location                                                                                           |
| ----------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| Signing, SSRF guard, settings, secrets, catalog, service, delivery jobs | `modules/webhooks/src/erp_webhooks/`                                                               |
| Hook validation + array binding                                         | same package, `hooks.py`, registered by `WebhooksModule`                                           |
| Metadata entity + permissions + navigation                              | `modules/webhooks/metadata/`, `modules/webhooks/module.yaml`                                       |
| Tables                                                                  | `modules/webhooks/migrations/0001_init.sql` (schema `webhooks`)                                    |
| Tenant Admin REST endpoints                                             | same package, `api.py` (relative paths; mounted at the stable `api_prefix` `/api/v1/webhooks`)    |
| Admin UI (widget + log panel)                                           | `modules/webhooks/frontend/src/`, slot outlet in `apps/web/src/views/FormView.tsx`                 |

## Secrets and settings

The signing secret is Fernet-encrypted with the engine-held key
`JUSTERP_WEBHOOK_SECRET_KEY` (base64 urlsafe 32 bytes, required in every
process that signs or provisions: API and worker). Ciphertext lives in
`webhooks.webhook_secret`, which has no metadata entity, so the generic
resource API can never return it. Rotation is online; there is no
re-encryption path for a key change, so changing the key orphans stored
secrets — rotate each subscription afterwards.

Delivery-time behaviour is tuned with:

| Variable                          | Default  | Meaning                                                            |
| --------------------------------- | -------- | ------------------------------------------------------------------ |
| `JUSTERP_WEBHOOK_ALLOW_HTTP`      | `false`  | allow plain HTTP targets (development only)                        |
| `JUSTERP_WEBHOOK_ALLOW_HOSTS`     | —        | comma list of hosts/CIDRs exempt from SSRF blocks (development)    |
| `JUSTERP_WEBHOOK_TIMEOUT_SECONDS` | `10`     | per-attempt request timeout                                        |
| `JUSTERP_WEBHOOK_MAX_BODY_BYTES`  | `262144` | signed body cap before the truncation stub                         |
| `JUSTERP_WEBHOOK_RETENTION_DAYS`  | `90`     | prune terminal rows older than this (`webhooks.prune`, daily) |

## SSRF posture

The target URL is validated at write time (creation rules) and again at
delivery time (resolve every answer, fail closed on any blocked IP, open
the socket to the validated IP with the original Host/SNI). HTTPS is
required unless `JUSTERP_WEBHOOK_ALLOW_HTTP` is set; credentials in the
URL are always refused; loopback, link-local (including cloud metadata),
private, reserved, multicast and IPv4-mapped addresses are blocked unless
listed in `JUSTERP_WEBHOOK_ALLOW_HOSTS`. Redirects are never followed.

## The `event_types` array binding

`event_types` is a Postgres `text[]` column behind a `multi_select`
field. The generic write path JSON-encodes every list (`_bind_value`),
which `text[]` rejects, so the `before_insert`/`before_update` hooks
hand the validated list over as a tuple — asyncpg binds tuples as
Postgres arrays natively and `_bind_value` passes tuples through.
Responses are fresh reads (native lists), and the `after_*` hooks
restore the list so hook side effects stay clean. No shared write-path
code was changed for this; keep it that way.

## Job payload convention

`send_job` (and the test/redeliver endpoints) must nest handler
arguments under `payload.args`: the runner invokes jobs as
`fn(ctx, *payload["args"], **payload["kwargs"])`, so a top-level
`delivery_id` never reaches the handler — the job silently does nothing
(the row stays `pending` with zero attempts).

## Retention and dead letters

`webhooks.prune` runs daily on the `default` queue and deletes
`succeeded`/`dead` rows older than the retention window. Disabling or
deleting a subscription parks pending/failed rows as `dead` via the
`trg_webhook_subscription_cleanup` trigger (delete also cascades the
secret row).

## Config-as-code stays kernel plumbing

The `webhooks` config kind (export/plan/apply of subscriptions without
secrets) stays in `packages/erp-core/src/erp_core/config/kinds.py` until
ticket #224 extracts config-as-code: it reads the `webhooks.*` tables,
degrades when the module is absent (empty export, apply fails with an
install hint), and never imports the module — syntactic validation and
secret encryption are kernel-local, while the full SSRF check stays on
the module's write path and at delivery time.
