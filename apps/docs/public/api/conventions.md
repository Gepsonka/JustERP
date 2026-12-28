---
title: "API conventions"
sidebar_position: 5
---

# API conventions

The rules every JustERP endpoint follows: versioning and deprecation, the
error envelope, idempotent retries, pagination, rate limits, field
selection, and conditional requests. The endpoint-by-endpoint listing lives
in the [API reference](../api-reference/index.md); authentication, the
filters DSL, bulk and aggregate stay in the [API guide](index.md).

## Versioning

- The public API is versioned in the path: `/api/v1/...`. It stays on
  `v1` and carries **no stability promise until the app is used in
  production**: until then a breaking change is made in place on `v1`
  (and recorded in the changelog), and there is no `v2` or date-based
  scheme. The deprecation policy below describes the intended behaviour
  once production deployments need it.
- The contract is split per kernel and per module. The kernel document
  (`apps/api/openapi/kernel.v1.json`, versioned by the API itself,
  currently `1.0`) covers the kernel routes only; each module with
  routes has its own snapshot (`apps/api/openapi/modules/<name>.json`)
  versioned by the manifest `version` (`x-module-version`). The
  [changelog](https://github.com/JustERP/JustERP/blob/master/apps/api/openapi/CHANGELOG.md)
  records kernel versions, `modules/CHANGELOG.md` the module versions.
  CI diffs every target on each PR and fails a breaking change that
  does not bump that target's version — a module break never bumps the
  kernel version, and excluding a module changes neither the kernel
  snapshot nor the kernel version (see the contributor page
  _OpenAPI contract_ in the internal docs).
- Module routes mount under `/api/v1/m/{module}/` by default; a module
  may declare a stable top-level `api_prefix` (for example
  `/api/v1/webhooks`). A prefix that collides with a kernel route or
  another module's prefix fails the build and is refused at enable
  time, so stable paths never shadow each other.
- Once a stability promise exists, one major version is served at a
  time: while a new major is in development, the current one keeps
  serving unchanged.
- Browse the document at `/docs` (self-hosted ReDoc, no sign-in) and the
  per-tenant document at `/docs/tenant` (paste a bearer token). Both
  pages load only first-party assets and work offline.

## Deprecation policy

1. An endpoint slated for removal is marked deprecated first: its
   responses carry `Deprecation: true` and a `Sunset:` HTTP-date, and its
   OpenAPI operation is flagged `deprecated` with a migration note.
2. Notice period: at least one minor release (or 90 days, whichever is
   longer) passes between deprecation and removal.
3. Removal happens in a new major version only, and is recorded in the API
   changelog. Clients should stop sending deprecated calls when they see
   the headers — not when the sunset date arrives.

## Errors

Every error response is `application/problem+json` with the same shape:

```json
{
  "type": "validation_error",
  "title": "Invalid crm.Customer document: 1 field problem(s)",
  "status": 400,
  "errors": [{ "field": "email", "message": "already exists" }]
}
```

- `type` is a stable kebab string to branch on; `status` always mirrors
  the HTTP status; `title` is the human-readable summary.
- Optional members: `detail` (one-line extra), `errors` (per-field
  problems on `400`/`422`), `details` (conflict extras such as
  `current_version` on `409`, the missing `right` and its `entity` on a
  `403`), `retry_after` (seconds on `429` and
  `503`).
- No endpoint returns a different body shape: request-shape failures
  (`422`), unknown routes (`404`), wrong methods (`405`), auth failures
  (`401`) and server failures (`500`) all use this envelope. The `500`
  body never leaks internals — just `internal_error`.

| Status | `type`                | Meaning                                                                                                                                                         |
| ------ | --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | `validation_error`    | Bad input; `errors` names the fields                                                                                                                            |
| `401`  | `unauthorized`        | Missing/invalid/expired token or revoked membership; `WWW-Authenticate: Bearer`                                                                                 |
| `403`  | `forbidden`           | Authenticated but not allowed                                                                                                                                   |
| `403`  | `tenant_suspended`    | The company is suspended. Every request in it is refused until it is reopened; the credentials are fine, so signing in again changes nothing.                   |
| `404`  | `not_found`           | Unknown entity, document or route                                                                                                                               |
| `405`  | `method_not_allowed`  | Wrong HTTP method for the path                                                                                                                                  |
| `409`  | `conflict`            | Stale version, name clash, or state violation; a stale version carries `current_version` in `details`                                                           |
| `410`  | `answer_gone`         | A repeated request went through the first time, and its answer is no longer kept; `details.records` names what it held                                          |
| `422`  | `validation_error`    | Request-shape or idempotency-key mismatch (same shape as `400`, distinct status)                                                                                |
| `429`  | `rate_limited`        | Slow down; `retry_after` seconds plus `Retry-After` and `RateLimit-*` headers                                                                                   |
| `500`  | `internal_error`      | Server failure; report it, then retry without changing the request                                                                                              |
| `503`  | `service_unavailable` | A service the API needs does not answer, such as the sign-in service; nothing is wrong with the token. Retry after `retry_after` seconds (`Retry-After` header) |

A NUL character (`\u0000`) or half of a Unicode surrogate pair can't be stored.
Every endpoint answers `400` with the code `unstorable_text` for the field that
contains one, wherever it was sent: body, query, path, header or file name. For a
body of more than 64 KB, or of more than about 1000 values, the field is just
`body`. In a bulk request with
`atomic=false` it is the error of that one item.

## Idempotency

The writes under `/api/v1/resource/...` (create, change, bulk, lifecycle
actions, comment create) and the change of settings accept an `Idempotency-Key` header: a
client-chosen unique value per operation (a UUID is a good default). So do
the module routes that make a document out of another one, such as an
invoice from an order, a payment for an invoice or the conversion of a
lead; the OpenAPI document lists the header at each route that takes it.

- No header: the request runs normally. Headers are opt-in, never required.
- Fresh key: the request runs and the success response is stored.
- Same key + same body: the stored status/body returns with an
  `Idempotent-Replay: true` header and no side effects — safe to retry
  after a timeout.
- The stored answer passes the checks of a read first. If you may no longer
  read the record type, the answer is `403`; if you can no longer see one of
  the records, or it was deleted, `404`. Both carry `details.went_through: true`:
  the first attempt was carried out, and nothing else is said about the record. (A
  bulk with `atomic=false` may still have had items that failed.) Fields you may
  no longer read are left out. The key stays used, so the retry never makes a
  second record.
- An answer that is **no longer kept**: `410` with the type `answer_gone`. The
  first request went through, and nothing was carried out this time. The
  answer's content is deleted when one of its records is anonymized, or when the
  comment it holds is edited or deleted. In rare cases it was never stored,
  because an anonymization ran at the same moment. `details.records` lists the
  records it held (`[{"entity": "crm.Customer", "id": "…"}]`): read them to go on,
  and don't send the request again with a new key.
- Same key + different body: `422` (the key already ran a different
  operation; generate a new key). Once the answer is no longer kept, this is a
  `410` too, because nothing is left to compare the body with.
- A change (`PATCH`) names the `version` it starts from, which its own first
  attempt has moved on. With the key a repeated change gets the first answer
  instead of the `409` for a stale `version`. `If-Match` counts as part of the
  body.
- Concurrent duplicates: the second request waits for the first to commit
  and replays it, or answers `409` while the first is visibly in flight —
  retry instead of double-applying.

Keys are scoped to the calling tenant and user. They are kept for 7 days, after
which the worker deletes them within minutes; until then a key stays used. Don't put
personal data into a key. Only success is stored: a `4xx`/`5xx` never consumes the key, so fix the
body and retry with the same key.

An answer that breaks off halfway says no more than one that never came: the
write may have happened. Repeat it with the same key and body until you can read
an answer; a `5xx` on the way says nothing about the attempts before it.

## Pagination

List endpoints page with cursor pagination: `limit` (bounded by the
server) plus an opaque `cursor` returned with each page. Pass the cursor
back for the next page; an invalid or expired cursor is `400`. Totals are
intentionally absent — count with the aggregate endpoint when you need one.

## Rate limits

Per-principal and per-tenant sliding-window buckets (plus an opt-in IP
flood guard in front of authentication). Every covered response carries
`RateLimit-Limit`, `RateLimit-Remaining` and `RateLimit-Reset`
(delta-seconds); a `429` additionally carries `Retry-After` and a
`retry_after` body field. Limits are configuration, not contract: read the
headers, back off exponentially, and never hard-code a request rate.

## Field selection

List and get-one accept `?fields=a,b`: the response keeps `id` (and, on
get-one, `version` for the next write) plus the named readable fields.
Unknown names are `400`; unreadable fields are silently absent, never an
error. Omit the parameter for the full document.

## Leaving out and emptying fields

The same rule holds for documents, settings and the rows of a table field, and
for every field type, custom fields included:

- A field you **do not send** stays as it is on `PATCH`. On create it gets its
  default. So does a row without an `id`, in a new document or added by a `PATCH`,
  and its required fields must be there.
- **`null` empties** an optional field. The default does not come back, neither
  now nor on a later `PATCH`. For a table field `null` means no rows, for
  attachments no files.
- A field that **needs a value** answers `422` with the code `must_not_be_empty`
  and the labels of the fields: "Must not be empty: Customer." `errors` names
  them (`customer`, or `lines[0].qty` in a row). This covers fields the module
  or the tenant made required, and fields the database always keeps a value for.
  Of the latter, those whose default is `0`, off or an empty text store that
  instead. The metadata (`GET /api/v1/meta/{entity}`) marks the first kind
  `required` and the others `needs_value`. A new document may leave a
  `needs_value` field out if it has a default; without one, leaving it out gets
  the same `422`.
- Emptying is a write like any other: it needs write access to the field, and a
  submitted document accepts it only for fields marked `allow_on_submit`.
- A module may fill an emptied field on purpose, such as the exchange rate of a
  purchase order. The response shows what was stored.

`""` is not `null`. Dates, numbers, selects and links refuse it with a `400`.
Optional text fields store it as an empty text. In a text field that is
`required`, or that needs a value and has a default, a text of nothing but
spaces counts as empty and gets the same `422` as `null`.

## Timestamps and JSON values

- `datetime` fields store instants (`timestamptz`). An input without an
  offset is UTC, and a date-only string (`"2026-05-06"`) is midnight UTC
  (`"2026-05-06T00:00:00+00:00"`), identically on create and
  `PATCH` and on every host — naive values never bind in the session
  timezone. An explicit offset is converted to UTC. An instant outside
  years 1–9999 (after conversion) is `400` naming the field.
- **Which day it is** depends on the caller's time zone: the one of their
  profile, else of their company, else the `Time-Zone` header of the request
  (an IANA name such as `Europe/Budapest`; the web app sends the browser's, and
  an unknown name is ignored), else UTC. A service account has no profile. The
  zone decides "today" in defaults, expressions and checks, the days, weeks and
  months of an aggregate over a `datetime` field, and what a day or a time
  **without an offset** means in a filter of a list, in a parameter of a report
  and in an imported file. Name the offset to be independent of it. Values in
  answers always carry their offset.
- `json` fields accept objects and arrays. Stored JSON text binds back
  byte-identical, so exact numbers (`12.50`, large integers) survive an
  unrelated `PATCH`; legacy scalar and `null` values already in storage
  survive the same way. New scalar numbers and booleans (`3`, `true`)
  are `400` naming the field — send an object or array. A string that
  is itself valid JSON (`"3"`) is stored as that JSON (number `3`):
  strings are the stored-text passthrough that keeps legacy scalars
  alive, while bare scalars are rejected. This asymmetry is intentional
  for storage fidelity; clients writing new values use objects/arrays.
- A row of a table field can be sent back as it was read, `null` cells
  included, without its read-only columns.
- Text (including inside `json` and custom fields) rejects NUL bytes,
  lone surrogates and nesting deeper than 1000 levels with a `400`
  naming the field, never a `500`.

## Conditional requests

- `GET` one and `GET` list return an `ETag` (`"<version>"` for one
  document, a content hash for a list page). Repeating the request with
  `If-None-Match` answers `304` with an empty body when nothing changed.
- `PATCH` accepts `If-Match` as an alias for the body `version`: a lone
  `If-Match: "3"` guards the write; when both are present they must agree
  (`400` otherwise); a stale value answers `409` with `current_version`
  like a stale body version. The `PATCH` response carries the new `ETag`.
