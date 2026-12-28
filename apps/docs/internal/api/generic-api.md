---
title: "Generic API"
---

# Generic API (`ARCHITECTURE.md` §12)

One REST surface serves every entity from compiled metadata. Tenancy comes
from the bearer token; callers never pass a tenant id. Unknown entities,
cross-tenant ids, and rows hidden by record rules all return `404` (never
`403`), so membership cannot be probed.

Child types are served under their own key too (never written: that is a
`400`). Their rows follow the parent document on every endpoint, so a row of
a hidden document is a `404` like the document (`ARCHITECTURE.md` §15.3).

## Endpoint table

| Method & path                                                 | Purpose                                | Success                           | Notes                                                                                                                                                                                                                                               |
| ------------------------------------------------------------- | -------------------------------------- | --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/v1/resource/{entity}`                               | List with keyset pagination            | `200` `{items, next_cursor}`      | `filters` (DSL below), `fields`, `order_by`, `limit` (default 20, max 200), `cursor`; `ETag` + `304` on `If-None-Match` (#104)                                                                                                                      |
| `GET /api/v1/resource/{entity}/search?q=`                     | Autocomplete over label fields         | `200`                             | `limit` default 10, max 50; accepts the same `filters` DSL as list (including `descendant_of`)                                                                                                                                                      |
| `GET /api/v1/resource/{entity}/aggregate`                     | Grouped counts/sums for dashboards     | `200` `{groups, total}`           | `group_by`, `measure`, `field`, `bucket`, `limit` (default 10, max 50; date buckets keep the newest, value groups fold the rest into `__other__`); see [Aggregate](#aggregate)                                                                      |
| `GET /api/v1/resource/{entity}/{id}`                          | Read one document                      | `200`                             | Includes custom fields and `version`; `?fields=a,b`, `ETag: "<version>"` + `304` on `If-None-Match` (#104)                                                                                                                                          |
| `GET /api/v1/resource/{entity}/{id}/rights`                   | May the caller change this document?   | `200` `{write, read_only_fields}` | Same answer as its `PATCH`: roles, shares and record rules (not the workflow state), and the fields above the caller's level (`lines.rate` for a row column; one that they may not even read is not named); `404` for a hidden document; issue #538 |
| `GET /api/v1/resource/{entity}/{id}/children`                 | Direct children of a tree document     | `200` `{items, next_cursor}`      | Tree entities only (`400` otherwise); permission-checked like a read (`403`/`404`); list semantics (`fields`, `order_by`, `limit`, `cursor`); issue #263                                                                                            |
| `GET /api/v1/resource/{entity}/{id}/ancestors`                | Path from a tree document to the root  | `200` `{items}`                   | Tree entities only; root-first full reads; hidden ancestors omitted like filtered rows; issue #263                                                                                                                                                  |
| `POST /api/v1/resource/{entity}`                              | Create                                 | `201`                             | Validated against the write spec (custom fields included); `Idempotency-Key` supported (#104)                                                                                                                                                       |
| `PATCH /api/v1/resource/{entity}/{id}`                        | Update; body carries `version`         | `200`                             | Stale `version` returns `409`; `If-Match` aliases the body `version`, response carries the new `ETag` (#104); `Idempotency-Key` supported (#421)                                                                                                    |
| `DELETE /api/v1/resource/{entity}/{id}`                       | Delete; body carries `version`         | `204` / `200`                     | Drafts hard-delete (`204`); submitted docs reject (`400`); cancelled docs soft-delete via `deleted_at` (`200`)                                                                                                                                      |
| `POST /api/v1/resource/{entity}/{id}/actions/submit`          | Submit a draft                         | `200`                             | Only `is_submittable` entities; `Idempotency-Key` supported (#104)                                                                                                                                                                                  |
| `POST /api/v1/resource/{entity}/{id}/actions/cancel`          | Cancel a submitted doc                 | `200`                             | Amend chain kept via `amended_from`                                                                                                                                                                                                                 |
| `POST /api/v1/resource/{entity}/{id}/actions/amend`           | Create an amend draft                  | `200`                             | Requires `create` grant                                                                                                                                                                                                                             |
| `POST /api/v1/resource/{entity}/bulk`                         | Bulk create/update, max 200 items      | `201` / `200` / `207`             | `?atomic=false` returns per-item results; larger sets belong to import/export jobs; `Idempotency-Key` supported (#104)                                                                                                                              |
| `POST /api/v1/import_export/import/{entity}`                  | Upload a CSV/XLSX file, get a preview  | `201` job + mapping preview       | Multipart `file`; returns suggested mapping, coerced sample rows, dry-run validation; see [Import and export](#import-and-export)                                                                                                                   |
| `POST /api/v1/import_export/import/{entity}/{job}/preview`    | Read the upload in another way         | `200` reading + sample rows       | `column_mapping`, `decimal_sign`, `date_order`; a missing setting is suggested; writes nothing                                                                                                                                                      |
| `POST /api/v1/import_export/import/{entity}/{job}/run`        | Run a previewed import                 | `200` summary + error report      | Same write path as create/update (hooks, naming, permission levels, record rules); per-row by default, `atomic` up to 1,000 rows                                                                                                                    |
| `GET /api/v1/import_export/import/{entity}/{job}`             | Import job status                      | `200` job                         | 404 for another tenant's or another user's job, or under another record type                                                                                                                                                                        |
| `GET /api/v1/import_export/import/{entity}/{job}/errors`      | Failed rows as CSV                     | `200` download                    | Original values plus `row`, `field`, `message`                                                                                                                                                                                                      |
| `POST /api/v1/import_export/export/{entity}`                  | Start an export job                    | `200` job + row summary           | `columns`, current `filters`/`order_by`, `format` csv/xlsx, `limit` (default 5,000, max 20,000); reads through the list endpoint                                                                                                                    |
| `GET /api/v1/import_export/export/{entity}/{job}`             | Export job status                      | `200` job                         | 404 for another tenant's or another user's job, or under another record type                                                                                                                                                                        |
| `GET /api/v1/import_export/export/{entity}/{job}/download`    | Download the export file               | `200` download                    | Requester or Tenant Admin only; deleted after 7 days; cells sanitized against formula injection                                                                                                                                                     |
| `GET /api/v1/resource/{entity}/{id}/timeline`                 | Version, workflow and comment history  | `200`                             | `kind: "comment"` items carry `body`, `mentions`, `edited`; deleted comments are tombstones                                                                                                                                                         |
| `GET /api/v1/resource/{entity}/{id}/comments`                 | List comments, newest first            | `200`                             | `limit` default 50, max 200; keyset over `(created_at, id)`; see [Comments](comments.md)                                                                                                                                                            |
| `GET /api/v1/resource/{entity}/{id}/mentionable`              | Members who may read the document      | `200`                             | `q` filter and `limit` (default/max 20); `{ id, label }` rows for the @mention picker; see [Comments](comments.md)                                                                                                                                  |
| `POST /api/v1/resource/{entity}/{id}/comments`                | Comment on a document                  | `201`                             | Author from the token; `body` 1–10,000 chars, at most 20 `mentions`; `Idempotency-Key` supported (#104); see [Comments](comments.md)                                                                                                                |
| `PATCH /api/v1/resource/{entity}/{id}/comments/{comment_id}`  | Edit a comment                         | `200`                             | Author only; sets `edited_at`                                                                                                                                                                                                                       |
| `DELETE /api/v1/resource/{entity}/{id}/comments/{comment_id}` | Delete a comment                       | `204`                             | Soft delete; author or Tenant Admin                                                                                                                                                                                                                 |
| `GET /api/v1/meta/{entity}`                                   | Compiled metadata for one entity       | `200` (+ `ETag`)                  | `read` grant required; `permlevel` fields filtered                                                                                                                                                                                                  |
| `GET /api/v1/meta/{entity}/views/{view}`                      | List/form/calendar definition          | `200` (+ `ETag`)                  | `list`, `form`, `calendar`                                                                                                                                                                                                                          |
| `GET /api/v1/meta/navigation`                                 | Menu for the tenant's enabled modules  | `200` (+ `ETag`)                  | Permission aware; child entities never appear                                                                                                                                                                                                       |
| `POST /api/v1/shares`                                         | Share a document with a user           | `201`                             | Needs `share` right; `shared_with_user_id: null` shares with everyone                                                                                                                                                                               |
| `GET /api/v1/shares?entity_key=&document_id=`                 | List a document's shares               | `200`                             | Needs `share` right                                                                                                                                                                                                                                 |
| `DELETE /api/v1/shares/{id}`                                  | Revoke a share                         | `204`                             | Needs `share` right                                                                                                                                                                                                                                 |
| `GET /api/v1/permissions/inspect`                             | Explain an allow/deny decision         | `200`                             | Tenant admins only; `user_id`, `entity_key`, `right`, optional `document_id`                                                                                                                                                                        |
| `GET /api/v1/openapi.json`                                    | OpenAPI for the caller's tenant        | `200` (+ `ETag`)                  | Custom fields included; grants gate each operation                                                                                                                                                                                                  |
| `GET /openapi.json`                                           | Global static document                 | `200`                             | Unchanged; not tenant scoped                                                                                                                                                                                                                        |
| Reports / import / export                                     | `POST` reports/run, import/export jobs | Planned                           | Separate tickets; bulk above is not the large-set path                                                                                                                                                                                              |

**A route that takes an `Idempotency-Key`** names the records in its answer when it
stores it: `complete_for_request(..., records=records_in(entity, body))`. An
anonymization finds the answer by these names and empties it
(`erp_core.kernel.stored_answers`, issue #550). Pass none only if the answer can
hold no personal data. An emptied answer is a `410` for whoever repeats the
request; `readable_replay` and `require_kept` see to that.

Filter DSL (`filters` query/body): operators `=`, `!=`, `<`, `<=`, `>`,
`>=`, `in`, `not_in`, `like`, `is_null`, `between`, `descendant_of`,
`ancestor_of`, with dot paths up to two joins (`customer.territory`, ...).
Tree operators walk the tree's parent link (issue #263): the value is a
document id or a tenant-scoped name (`include_self` keeps the anchor),
compiled to one tenant-scoped, depth-bounded, cycle-safe recursive CTE;
unknown anchors answer an empty result, never an existence leak. Pagination
is keyset (`order_by` + `limit` + `cursor`); mismatched cursors return `400`.

`order_by` takes one field, with `-` in front for descending; without it the
last changed document comes first. Documents without a value come last in both
directions, and documents with the same value are ordered by `id`.
[ADR 0006](../adr/0006-index-management.md) says which sorts read an index.

Every write passes through the same path: validation, permissions, record
rules, hooks, naming, audit and outbox. Optimistic locking is mandatory on
update and delete (`version` in the body; stale returns `409`).
Lifecycle actions need it too, and compare it before they judge the
document's state: an outdated request is a `409` with `current_version`,
an up-to-date one the state rules out is a `400`. Deleting a draft and
amending also lock the document before they touch another row, so a second
amend at the same moment waits for the first and takes the next name.

## List

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/resource/crm.Customer?limit=20&order_by=customer_name"
```

```json
{
  "items": [{ "id": "...", "name": "CUST-0001", "customer_name": "Acme", "version": 1 }],
  "next_cursor": "ey..."
}
```

## Bulk

Atomic (default) — all or nothing:

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  http://localhost:8000/api/v1/resource/crm.Customer/bulk \
  -d '{"mode": "create", "items": [{"customer_name": "Acme"}, {"customer_name": "Globex"}]}'
```

Non-atomic (`?atomic=false`) — per-item results with the single-endpoint
error shape plus the item index:

```json
{
  "items": [{"id": "...", "customer_name": "Acme", "version": 1}, null],
  "errors": [
    {"index": 1, "status": 400, "type": "validation_error", "title": "...", "errors": {...}}
  ]
}
```

Rules: `mode` is `create` or `update`; updates carry `id` plus `version`.
Hard cap is 200 items per request — above that the API answers `400` and
points at the import/export jobs, which own the large-set path. Statuses:
atomic create `201`, atomic update `200`, non-atomic `207` when any item
fails (or `200`/`201` when all pass).

## Import and export

Jobs live in `import_export.transfer_job` (the `import_export` module's own
migration; every query scoped by `tenant_id`,
requester-or-Tenant-Admin reads). The flow is
upload → preview (suggested mapping, coerced sample, dry-run validation
of the first 25 rows inside a rolled-back transaction) → run. Every row
goes through the single write path (`create_document` / `patch_document`),
so hooks, naming series, permission levels and audit run exactly as for
API writes; `on_error=fail` aborts the whole import (the request
transaction rolls back) and `atomic` additionally caps the file at 1,000
rows. Exports page through `list_documents`, so record rules and field
permission levels apply exactly as in the list.

Numbers and dates are read in one way for the whole import (`decimal_sign`,
`date_order`; `erp_import_export/reading.py`, rules in `erp_core.sdk.written`).
The preview suggests it from values that can be read in one way only, then from
the person's language. A run without the settings reads only `1234.56` and ISO
dates; a file that contradicts itself is a `400` before anything is written.
Cells of an XLSX file keep their type and do not depend on the settings.

Defaults (all capped by environment overrides, see `erp_import_export/limits.py`):
uploads 10 MiB / 10,000 rows / 100 columns, XLSX unpack 64 MiB and 1,000
archive members, export default 5,000 rows max 20,000, error reports keep
the first 1,000 failures, results expire after 7 days.

Security notes: CSV delimiters are limited to comma, semicolon
and tab; XLSX parsing is read-only with external entities disabled;
export cells starting with `=`, `+`, `-`, `@`, tab or CR are prefixed
with a single quote; error messages never carry other tenants' data; the
upload endpoints share the expensive-endpoint rate limit.

Rights (`erp_import_export/access.py`): an export needs `export` on the type
besides `read`; with an owner-only grant it is limited to the caller's own
records. An upload needs `create`, a run `create` or `write` by its mode, and every row
is checked again by the write path. A job is visible to its requester and to
Tenant Admin, anything else is `404`. The run and the download check the
rights anew, and the download also compares the exported fields and record
ids with what the caller may see now (`transfer_job.shown`).

## Aggregate

Small dashboard counts without report definitions. `group_by` must be a
readable `select`, `check`, `link`, or `date`/`datetime` (with `bucket`)
field; `measure` is `count` (default), `sum`, `avg`, `min` or `max`, and
every measure except `count` needs `field`, a readable numeric field.

Groups whose rows all lack a value: `sum` yields `0` for the group, while
`avg`, `min` and `max` leave the group out entirely. The folded tail and
the `total` follow the same rule, so `sum` totals still cover every
filtered row while the other measures only cover rows with values.

Date buckets are `day` (default), `week`, `month` or `year` and always
come back oldest-first, so line and area cards draw a real time axis. When
there are more buckets than `limit` (default 10, max 50), the response
keeps the most recent `limit` buckets and never folds the rest into an
`Other` point; `total` still covers every filtered row.

Value-ordered groups cap at 50 and the remainder collapses into one
folded group with the reserved key `__other__` (which can never be a real
value) and `"other": true`, so a genuine `"other"` option stays a
separate group. `filters` accepts the same DSL as the list endpoint.

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "http://localhost:8000/api/v1/resource/crm.Customer/aggregate?group_by=status"
```

```json
{ "groups": [{ "key": "Active", "label": "Active", "value": 2 }], "total": 2 }
```

The caller needs the `read` grant; tenant scope and record rules apply
exactly as in the list endpoint. Unknown, unreadable, or `permlevel`-hidden
fields return `400`, as do identifiers that fail validation (identifiers
never reach SQL unquoted). `link` groups resolve to the target's display
label (its title field, else `name`) only when the caller may read the
target: without the target `read` grant, or for rows hidden by the
target's record rules, the label falls back to the raw id. Empty groups
come back as `{"key": null, "label": "Not set", ...}` and date buckets
as `{key, label, value}` with the label already formatted. See
[Adding a chart](../contributing/adding-a-chart.md) for the frontend cards.

## Navigation

```bash
curl -H "Authorization: Bearer $TOKEN" \
  http://localhost:8000/api/v1/meta/navigation
```

```json
{
  "navigation": [
    { "section": "CRM", "label": "Customers", "path": "/app/crm.Customer", "icon": "Users" },
    { "section": "Core", "label": "Company", "path": "/app/core.Company", "icon": "Building2" },
    {
      "section": "Billing",
      "label": "Billing settings",
      "path": "/app/settings/billing.Settings",
      "singleton": true
    }
  ],
  "enabled_modules": ["billing", "core", "crm"]
}
```

Entries the caller may not `read` are omitted, as are modules with nothing
visible and all child entities; `enabled_modules` lists exactly the
modules that have at least one visible item (empty when the caller may
see nothing). A `path` entry of a manifest that also names an `entity`
stands for that entity: it follows its `read` grant, and the entity gets no
automatic row. Singleton settings entities link to their settings form:
the entry carries `"singleton": true` and
`path: "/app/settings/{entity}"` — the shell renders those under a
Settings area grouped by app instead of the regular navigation (see
[Settings](settings.md)). `ETag` covers the metadata version plus the
rendered menu; send `If-None-Match` to get `304`. The shape matches
`navigationEntrySchema` in `packages/engine-web`, grouped into sections by
`groupNavigation()`.

## Per-tenant OpenAPI

```bash
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/v1/openapi.json
```

Generated from the compiled metadata of the tenant's enabled entities, so
custom fields appear exactly where validation enforces them (create/update
schemas are the write-spec models). Operations the caller lacks grants for
are omitted. `ETag` round-trips with `304` like the meta endpoints.

## Rate limiting

Sliding windows per verified `(tenant_id, principal_type, user_id)` plus
a wider per-tenant bucket. The limit runs as a router dependency AFTER
`get_request_context` verifies the bearer token, so only verified claims
ever reach a bucket key: forged, expired, or missing tokens fail with
`401` before any tenant or user counter is touched, and an attacker
naming a victim tenant cannot burn the victim's budget. A service
principal never shares a user's bucket even inside the same tenant. A
separate best-effort bucket keyed on the connected peer
(`request.client.host`) can resist floods of invalid tokens before auth
rejects them, but it is OFF by default (`0` = disabled) and only
installed when set to a positive value: behind a reverse proxy or
ingress (the `ARCHITECTURE.md` §21 deployment, and the `web` nginx
proxying `/api/`) every client appears as the proxy address and would
share one bucket, 429ing the whole installation under normal load — so
only enable it when clients reach the API directly. Trusting
`X-Forwarded-For` is deliberately not implemented (no trusted-proxy
configuration exists); the per-user and per-tenant limits after
authentication are the supported protection:

| Variable                           | Default | Meaning                                        |
| ---------------------------------- | ------- | ---------------------------------------------- |
| `RATE_LIMIT_ENABLED`               | `true`  | Kill switch                                    |
| `RATE_LIMIT_MAX_REQUESTS`          | `1000`  | Per-principal hits per window                  |
| `RATE_LIMIT_WINDOW_SECONDS`        | `60`    | Per-principal window                           |
| `RATE_LIMIT_TENANT_MAX_REQUESTS`   | `5000`  | Per-tenant hits per window                     |
| `RATE_LIMIT_TENANT_WINDOW_SECONDS` | `60`    | Per-tenant window                              |
| `RATE_LIMIT_IP_MAX_REQUESTS`       | `0`     | Per-client-address hits (`0` = guard disabled) |
| `RATE_LIMIT_IP_WINDOW_SECONDS`     | `60`    | Per-client-address window (only when enabled)  |

Over the limit answers `429` with a `Retry-After` header. `GET /health`,
`/docs` (plus `/docs/tenant` and its self-hosted bundle), `/redoc`
(redirect), `/openapi.json` and `GET /api/v1/openapi.json` are
exempt. Limitation: counters are in process memory, so each API replica
enforces its own budget — a shared store (Redis) arrives in a later ticket
and does not change this contract.

## Engine strictness

| Variable                   | Default | Meaning                                                                  |
| -------------------------- | ------- | ------------------------------------------------------------------------ |
| `STRICT_GLOBAL_DECORATORS` | `false` | Fail startup on global-decorator orphans instead of warning (issue #192) |

Modules must register hooks and controllers from `Module.register`
(`ctx.hooks.register` / `ctx.controllers`); the global `@hook` /
`@controller` / `@extends` decorators are for tests and examples only.
At startup the engine logs one `WARNING` per globally decorated function
or class that never reached the frozen registries, naming it and telling
the author to register it. With the switch on, the same orphans raise a
startup error instead. Hooks should raise `DomainError`, but a bare
`ValueError` from a hook maps to the `400` `validation_error` shape
carrying the message (anything else still escapes as a `500`).
