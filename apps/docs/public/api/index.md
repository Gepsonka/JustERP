---
title: "API guide"
sidebar_position: 4
---

# API guide

How to call the JustERP API: authentication, the filters DSL, pagination,
optimistic locking, errors, bulk, aggregate, rate limits, and the
per-tenant OpenAPI document. The endpoint-by-endpoint listing lives in
the [API reference](../api-reference/index.md) — generated per
distribution from the OpenAPI documents, with a page per optional
module, never hand-copied. Anything the OpenAPI cannot say is
explained here.

## Authentication

Every request carries a JWT issued by the auth sidecar in the
`Authorization: Bearer <jwt>` header. A signed-in browser session gets
one from `GET /auth/token` (an ES256 token, valid for one hour, verifiable
against `/auth/jwks`) and fetches a new one before it expires. The API verifies the token and
resolves the caller's tenant memberships from it:

- No or invalid token → `401`. The body distinguishes expired tokens
  from revoked memberships so clients can tell "sign in again" apart
  from "you lost access".
- The token can't be checked because the sign-in service doesn't answer →
  `503`. Keep the token and try again after `Retry-After` seconds.
- Valid token, wrong tenant → `403`. Tenant isolation failures are
  always `403`, never `404`: the API does not leak other tenants'
  existence.
- The active tenant comes from the session, never from a query
  parameter or request body. List memberships with
  `GET /api/v1/session/tenants`; switch with
  `POST /api/v1/session/switch-tenant`, then fetch a fresh token from
  `GET /auth/token` so it carries the new tenant.
- A program signs in with a [service account](service-accounts.md). It has
  scopes instead of roles, and can call only the endpoints that are open to
  service accounts.

Planned (ticket #104): **personal API keys** for a person's own scripts.
A key belongs to one user, is limited to that user's tenant
and permissions, can be revoked, and is stored only as a hash. OAuth client
credentials may follow. Until keys exist, use an access token from
`GET /auth/token` (signed in through the web app's auth sidecar session).

Permissions are grants of (`role`, `entity`, `right`) resolved per
request. A missing grant is `403`; the per-tenant document (below)
only lists operations the caller's roles allow.

## Filters DSL

List, bulk and aggregate endpoints accept a `filters` query parameter
with a JSON expression. Operators: `=`, `!=`, `<`, `<=`, `>`, `>=`,
`in`, `not_in`, `like`, `is_null`, `between`, `descendant_of`,
`ancestor_of`. A condition names a `field`, an `op` and a `value`;
conditions combine with `and` and `or` (there is no `not`). A dotted field
follows links to the linked document, up to two levels, for example
`customer.territory`. `like` is case-sensitive, and `%` stands for any text.

```text
GET /api/v1/resource/crm.Customer?filters={"and":[{"field":"status","op":"=","value":"Active"},{"field":"created_at","op":">=","value":"2026-01-01"}]}
```

Unknown fields, unknown operators and type mismatches are `400` with a
message naming the offending clause — never an empty result. So is a value
that no such field can hold, for example a number outside the field's range or
a text with a NUL byte. A comparison with `null` is a `400` as well: ask for
empty or filled fields with `{"field": "…", "op": "is_null", "value": true}`,
or `false`. In `like`, `%` and `_` match anything and `\` takes the
next character literally: a pattern that ends in a single `\` is a `400` too.
Hierarchical data uses the tree operators instead of id lists:
`descendant_of` matches the subtree below an anchor document,
`ancestor_of` the chain above it, on the tree's parent link field:

```text
GET /api/v1/resource/inventory.Warehouse?filters={"field":"parent_warehouse","op":"descendant_of","value":"WH-00001"}
```

The value is a document id or a tenant-scoped name; unknown ids and
names answer an empty result, never an existence leak, and an ambiguous
name is a `422`. `include_self: true` keeps the anchor row itself.
Every CTE level is tenant-scoped, bounded by the entity's `max_depth`
and cycle-safe; record rules and permissions apply as for any other
filter. Tree entities also serve their structure directly:
`GET /api/v1/resource/{entity}/{id}/children` (direct children, list
semantics) and `.../ancestors` (path to the root, root-first), both
permission-checked like reads. See [Tree entities](authoring/trees.md).

## Pagination

List endpoints page with cursor pagination: `limit` (bounded by the
server) plus an opaque `cursor` returned with each page. Pass the cursor
back for the next page; an invalid or expired cursor is `400`. Totals
are intentionally absent — count with the aggregate endpoint when you
need one.

## Aggregates

`GET /api/v1/resource/{entity}/aggregate?group_by=status&measure=sum&field=grand_total`
groups the documents you may read and answers `{groups, total}`. Measures are
`count`, `sum`, `avg`, `min` and `max`. `limit` (10, at most 50) counts groups; the
rest is one more group, `__other__`, except by date.

Amounts are never added up across currencies. When the field is an amount that names
its currency, there is one entry in `groups` per key and currency, each with a
`currency` (`null` for documents without one). `totals` has the measure per currency,
and `total` is `null` when there is more than one:

```json
{
  "groups": [
    { "key": "Submitted", "label": "Submitted", "currency": "HUF", "value": 90000 },
    { "key": "Submitted", "label": "Submitted", "currency": "EUR", "value": 7 }
  ],
  "total": null,
  "totals": [
    { "currency": "HUF", "value": 90000 },
    { "currency": "EUR", "value": 7 }
  ]
}
```

## Optimistic locking and 409

Every write of an existing document requires its current `version`.
`PATCH`, `DELETE`, lifecycle actions and settings writes compare the
supplied version and answer `409` when it is stale, with the document's
`current_version` in `details` — re-read, re-apply, retry. `PATCH` also
accepts `If-Match` as an alias for the body `version` (see
[API conventions](conventions.md#conditional-requests)). Lifecycle
actions and workflow transitions compare the version before they look at
the document's state: if someone else moved the document first, you get
`409`, not a `400` about the new state. Submitted documents are read-only
except for fields flagged `allow_on_submit`; attempting anything else is
`400` (or `409` on a version clash after amend).

## Errors

Every error is `application/problem+json` with a stable `type`
discriminator — the full table lives in
[API conventions](conventions.md#errors):

| Status | `type`                | Meaning                                                                                               |
| ------ | --------------------- | ----------------------------------------------------------------------------------------------------- |
| `400`  | `validation_error`    | Bad input; `errors` names the fields                                                                  |
| `401`  | `unauthorized`        | Missing/invalid/expired token or revoked membership                                                   |
| `403`  | `forbidden`           | Authenticated but not allowed                                                                         |
| `403`  | `tenant_suspended`    | The company is suspended; every request in it is refused until it is reopened                         |
| `404`  | `not_found`           | Unknown entity, document or route                                                                     |
| `409`  | `conflict`            | Stale version, name clash, or state violation; a stale version carries `current_version` in `details` |
| `422`  | `validation_error`    | Request-shape error (see the reference schemas)                                                       |
| `429`  | `rate_limited`        | Slow down; `retry_after` seconds and a `Retry-After` header                                           |
| `503`  | `service_unavailable` | A service the API needs does not answer; keep the token and retry after `retry_after` seconds         |

## Bulk

`POST /api/v1/resource/{entity}/bulk` applies a list of creates,
updates and deletes in one round trip. Two modes: all-or-nothing
(`atomic=true`, any item failure fails the batch with `400`/`409`) or
per-item results. Each item carries its own `version` for locking; bulk
limits are enforced per request.

## Aggregate

`GET /api/v1/resource/{entity}/aggregate` groups by a field with a
measure (`count`, `sum`, `avg`, `min`, `max`) over an optional numeric
field, optional time `bucket`, and the same `filters` DSL as list.
Use it for dashboard numbers instead of paging through documents.

## Rate limits

Per-tenant and per-user buckets, plus a best-effort IP flood guard in
front of authentication. Exceeding a bucket answers `429` with a
`Retry-After` header and a `retry_after` body field; every covered
response carries `RateLimit-Limit`/`Remaining`/`Reset` (see
[API conventions](conventions.md#rate-limits)). Limits are
configuration, not contract: read the headers, back off exponentially,
and never hard-code a request rate.

## Per-tenant OpenAPI

`GET /api/v1/openapi.json` serves the document for the caller's tenant:
the global shapes from the [API reference](../api-reference/index.md),
minus every operation the caller's roles lack grants for, plus the
tenant's custom fields in the per-entity `Create`/`Update` models, plus
the enabled modules' routers. It carries an `ETag` (version + metadata
fingerprint) and answers `304` when nothing changed — cache it per
session, not per request. Metadata, view and navigation endpoints behave
the same way (`304` on match).

## Interactive reference

Browse the static document at `/docs`: self-hosted ReDoc, no sign-in,
no network beyond this origin. The per-tenant document has its own page
at `/docs/tenant` — paste a bearer token and it fetches
`GET /api/v1/openapi.json` with that token, then renders it the same
way. The token never leaves your browser except for that same-origin
fetch.
