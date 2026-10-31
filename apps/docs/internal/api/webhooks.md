---
title: Outbound webhooks (operator notes)
---

Implementation notes for the webhook subsystem (issue #55,
`ARCHITECTURE.md` §13.4). Tenant-facing behaviour lives in the
[public admin guide](/administration/webhooks).

## Pieces

| Piece                                                                   | Location                                                                                                                        |
| ----------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| Signing, SSRF guard, settings, secrets, catalog, service, delivery jobs | `packages/erp-core/src/erp_core/webhooks/`                                                                                      |
| Hook validation + array binding                                         | same package, `hooks.py`, registered by `CoreModule`                                                                            |
| Metadata entity + permissions + navigation                              | `modules/core/metadata/`, `modules/core/module.yaml`                                                                            |
| Tables                                                                  | `supabase/migrations/0027_*`, `0028_*`, `0029_*`; entity table in `modules/core/migrations/0005_*` (+ `0006_*` title follow-up) |
| Tenant Admin REST endpoints                                             | `apps/api/src/erp_api/webhooks.py`                                                                                              |
| Admin UI (widget + log panel)                                           | `modules/core/frontend/src/`, slot outlet in `apps/web/src/views/FormView.tsx`                                                  |

## Secrets and settings

The signing secret is Fernet-encrypted with the engine-held key
`JUSTERP_WEBHOOK_SECRET_KEY` (base64 urlsafe 32 bytes, required in every
process that signs or provisions: API and worker). Ciphertext lives in
`core.webhook_secret`, which has no metadata entity, so the generic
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
| `JUSTERP_WEBHOOK_RETENTION_DAYS`  | `90`     | prune terminal rows older than this (`core.webhooks.prune`, daily) |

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

`core.webhooks.prune` runs daily on the `default` queue and deletes
`succeeded`/`dead` rows older than the retention window. Disabling or
deleting a subscription parks pending/failed rows as `dead` via the
`trg_webhook_subscription_cleanup` trigger (delete also cascades the
secret row).
