---
title: Outbound webhooks (operator notes)
---

Implementation notes for the webhook subsystem (issues #55, #222,
`ARCHITECTURE.md` §13.4). The feature is the optional `webhooks` module
now: install it (`erp modules install webhooks`) and enable it per tenant
before any of the below exists. Tenant-facing behaviour lives in the
[public admin guide](/administration/webhooks).

## Pieces

| Piece                                                                   | Location                                                                                       |
| ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Signing, SSRF guard, settings, secrets, catalog, service, delivery jobs | `modules/webhooks/src/erp_webhooks/`                                                           |
| Hook validation + array binding                                         | same package, `hooks.py`, registered by `WebhooksModule`                                       |
| Metadata entity + permissions + navigation                              | `modules/webhooks/metadata/`, `modules/webhooks/module.yaml`                                   |
| Tables                                                                  | `modules/webhooks/migrations/0001_init.sql` (schema `webhooks`)                                |
| Tenant Admin REST endpoints                                             | same package, `api.py` (relative paths; mounted at the stable `api_prefix` `/api/v1/webhooks`) |
| Admin UI (widget + log panel)                                           | `modules/webhooks/frontend/src/`, slot outlet in `apps/web/src/views/FormView.tsx`             |

## Secrets and settings

The signing secret is Fernet-encrypted with the engine-held key
`JUSTERP_WEBHOOK_SECRET_KEY` (base64 urlsafe 32 bytes, needed by every
process that signs or provisions: API, worker and `erp config apply`). Ciphertext lives in
`webhooks.webhook_secret`, which has no metadata entity, so the generic
resource API can never return it. Rotation is online; there is no
re-encryption path for a key change, so changing the key orphans stored
secrets — rotate each subscription afterwards.

Without a usable key `erp_webhooks.secrets` raises `WebhookKeyError` (503), and for a
secret stored with another key `UnreadableSecretError` (400). `deliver` counts both as a
failed attempt, so the usual retries go on. `GET /event-types` and
`GET /subscriptions/{id}/deliveries` answer with `server_key` (`set`, `missing` or
`invalid`), and the second also with `secret_readable`; the form shows its notice from
these. The worker logs at `INFO` when it starts without a usable key; the API, whose
modules register before its logging is set up, answers with the `server_key` above.

These variables tune the module:

| Variable                                      | Default | Meaning                                                               |
| --------------------------------------------- | ------- | --------------------------------------------------------------------- |
| `JUSTERP_WEBHOOK_ALLOW_HTTP`                  | `false` | allow plain HTTP targets (development only)                           |
| `JUSTERP_WEBHOOK_ALLOW_HOSTS`                 | —       | comma list of host names, IPs and CIDRs in the operator's own network |
| `JUSTERP_WEBHOOK_DELIVERY_LOG_RETENTION_DAYS` | `90`    | prune terminal rows older than this (`webhooks.prune`, daily)         |

The time limit of one attempt (10 seconds) and the size limit of the signed body
(256 KiB) are constants: `DEFAULT_TIMEOUT_SECONDS` in `ssrf.py`, `MAX_BODY_BYTES` in
`delivery.py`.

## SSRF posture

The target URL is validated at write time (creation rules) and again at
delivery time (resolve every answer, fail closed on any blocked IP, open
the socket to the validated IP with the original Host/SNI). HTTPS is
required unless `JUSTERP_WEBHOOK_ALLOW_HTTP` is set; credentials in the
URL are always refused; loopback, link-local (including cloud metadata),
private (`fec0::/10` included), reserved and multicast addresses are blocked, and
so are the metadata addresses of clouds (`_METADATA` in `ssrf.py`). An
IPv4-mapped address counts as the IPv4 one; an IPv4-translated, 6to4, Teredo or
NAT64 address is refused when the IPv4 address inside is. A NAT64 prefix that a
network chose itself can't be recognised. Redirects are never followed.

`JUSTERP_WEBHOOK_ALLOW_HOSTS` makes exceptions. An IP or CIDR opens those
addresses, whatever name leads there, except metadata addresses: only an entry of
that one address opens those. A host name opens the private and loopback
addresses it resolves to, for deliveries to exactly this name. It never opens
link-local, metadata, reserved or multicast addresses: whoever controls the name's
DNS entry could otherwise fetch the server's cloud credentials.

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

## Places and old deliveries

The worker makes up to three deliveries at once (`WEBHOOK_PLACES` in
`erp_worker.runner`), one for each company, so a slow receiver holds up only the
deliveries of its own company. They are shared out like the jobs of the queue
`long` (`erp_worker.places`).

`webhooks.deliver` does not send a delivery that was due more than 24 hours ago,
for example because no worker served the queue. It ends as `dead` with a
`last_error` that begins with `expired:`. The time counts from
`next_attempt_at`, so later attempts and **Redeliver** are not affected.

## Retention and dead letters

`webhooks.prune` runs daily on the `default` queue and deletes
`succeeded`/`dead` rows older than the retention window. Disabling or
deleting a subscription parks pending/failed rows as `dead` through the
module's after-write hook on `webhooks.webhook_subscription`
(`erp_webhooks.cleanup`, issue #359), on every path that writes
subscriptions (resource API, config-as-code apply); the delete also
cascades the secret row.

## Config-as-code kind (module-owned)

The `webhooks` config kind (export/plan/apply of subscriptions without
secrets) is contributed by this module through the kernel kind
interface (`Module.config_kinds`, issue #224): it reads the
`webhooks.*` tables, is simply unused when the `config_as_code` engine
is absent, and never does network IO — syntactic validation and secret
encryption are kind-local (the engine-held key read straight from the
environment), while the full SSRF check stays on the module's write
path and at delivery time.
