# Kernel API changelog (issues #104 and #221)

The versioned contract of the kernel document (`kernel.v1.json`, the
kernel routes of `GET /openapi.json`). One major version at a time: a PR
that makes a breaking change to a kernel path (see
`tools/ci/openapi_diff.py` for the classifier) must bump `info.version`
in `create_app()` and add an entry here, or the `openapi-contract` CI
scope fails. A breaking change in a module bumps that module's manifest
`version` (and its section in `modules/CHANGELOG.md`) instead — never the
kernel version. Entries before the #221 split may still mention module
surfaces that now live in their own snapshots; those modules' changes are
recorded in `modules/CHANGELOG.md`. The full deprecation policy lives in
the public API conventions page
(`apps/docs/public/api/conventions.md`).

## Unreleased (changed answers, no version bump)

No path or schema changes, but a client that relies on the old answers must
be adapted:

- Days are those of the caller's time zone (issue #538): their profile's, else
  their company's, else the one in the `Time-Zone` header, else UTC as before.
  This is the day "today" in defaults and expressions, the days, weeks and months
  of `GET /resource/{entity}/aggregate` over a `datetime` field, and what **a day
  or a time without an offset means in a filter**. In a document that is written
  it stays UTC.
- `GET /resource/{entity}/aggregate` with `sum`, `avg`, `min` or `max` of an amount
  that names its currency has one group per key and currency, with `currency`, and
  `totals` per currency (issue #539). **`total` is `null`** when there are several;
  it added them up before.
- `null` in a field that needs a value answers `422` (`must_not_be_empty`) with
  the label of the field, on documents, settings and rows (issue #449). **In a
  row this was a `400`**, or, for a column with a default, the default was
  stored without a word.
- A text of nothing but spaces in a required text field answers `422`, code
  `required`, on documents, settings and rows (issue #514). It was stored before,
  or refused with a `400`. So does one in a text field that needs a value and has
  a default.
- A row that a `PATCH` adds gets the defaults of its fields, and a required field
  that is missing in it is refused, as in a new document (issue #514).
- Leaving out a field that needs a value and has no default answers `422`, code
  `required`, instead of a `400` "This value is not valid." (issue #514).
- `null` empties an optional field on every write of a document or of
  settings; most types answered `400` before.

- Every request in a suspended tenant answers `403` with the type
  `tenant_suspended`, and `POST /api/v1/session/switch-tenant` to one too
  (issue #397).
- `GET /api/v1/session/tenants` and `POST /api/v1/session/switch-tenant` refuse a
  service account with `403`. The first answered an empty list, the second `401`
  (issue #397).
- `GET /health` answers `503` once the internal listener has stopped (issue #397).

## Unreleased (additive, no version bump)

- `core.Company` has `time_zone`. The memberships of `GET /api/v1/session/tenants`
  have the `time_zone` that applies to the caller, or `null` when neither they nor
  their company set one (issue #538).
- Every request may name the zone of the device in a `Time-Zone` header (issue #538).
- `GET /api/v1/session/tenants` gives the `status` of each tenant. It and
  `switch-tenant` also answer when the token's own tenant is suspended or has put
  the caller out. `GET /api/v1/me` has `left_tenant` (issue #397).
- `GET /api/v1/resource/{entity}/{document_id}/rights` answers
  `{"write": …, "read_only_fields": […]}`: whether the caller may change this
  record, by roles, shares and record rules, and which fields they read but may
  not change, by their permission level; a row column is `lines.rate` (issue #538).
- Entity metadata has `caller_read_only_fields`: the same fields for a new record
  (issue #538).
- In entity metadata, the states and transitions of `workflow` have a `label`
  where the caller's language has another word for the `name`. Documents and
  actions keep using the `name` (issue #538).
- `GET /api/v1/meta/strings` also has `roles.<name>`: what the roles of the
  tenant's modules are called in that language (issue #538).
- A repeated request with an `Idempotency-Key` answers `410` (`answer_gone`,
  `details.records`) when its stored answer is no longer kept, for example
  after an anonymization (issue #550).
- `PATCH /api/v1/resource/{entity}/{id}` and `PATCH /api/v1/settings/{entity}`
  take an `Idempotency-Key`, as the creates do: a repeated change gets the
  answer to the first instead of a `409` (issue #421).
- The record types of `GET /api/v1/access/service-accounts/record-types` have `module_label`,
  the name of the module in the caller's language (issue #536).
- The row columns in `options.fields` of a table field have `default`, and show
  what the tenant (issue #514) and other modules (issue #538) changed on the
  row's fields.
- Entity metadata has `needs_value` on a field: it is not `required`, and the
  API still refuses to empty it (issue #449). A column in the `options.fields`
  of a table carries it only when it is true.
- Realtime hints over server-sent events (issue #326): `GET
/api/v1/realtime/stream?entity=<key>&entity=<key>...` streams live
  invalidation hints (`{entity, id, version, event}`, no field values)
  as `text/event-stream`, replacing Supabase Realtime Broadcast. The
  bearer token travels in the `Authorization` header (never the URL);
  every entity needs `read` (403 otherwise, 404 for unknown entities);
  only the caller's tenant hints are sent; heartbeat comments keep
  proxies from closing idle streams; open streams count against new
  `RATE_LIMIT_STREAMS_PER_USER` (10) / `RATE_LIMIT_STREAMS_PER_TENANT`
  (100) caps (429 past either). Generic submit/cancel now emit the
  standard `<Entity>.submitted` / `<Entity>.cancelled` outbox types
  (ARCHITECTURE.md §13.2) instead of the action names `.submit` /
  `.cancel`, so the webhooks catalog and the events queue see the names
  they promise: a custom subscription to the literal old names stops
  firing. Purely additive: one new path, no existing operation or
  schema changed.
- Country pack catalog (issue #64): `GET /api/v1/countries` lists the
  registered country packs with the tenant availability verdict and the
  company's selected country; `GET /api/v1/countries/{code}` returns one
  pack. Two new paths and their schemas (`CountryDefaultsOut`,
  `CountryPackOut`, `CountryListOut`, `CountryPackResponse`). The new
  `CountryDefaultsOut` carries only fields consumed today (language,
  currency, tax-id label/pattern/hint, suggested provider); unused
  date/number/weekday/address/fiscal fields were removed before release.
  Purely additive to existing paths: no existing operation changed.
- Caller rights in entity metadata (issue #272): `GET /api/v1/meta/{entity}`
  now reports the caller's entity-level rights (`create`, `write`,
  `delete`, `submit`, `cancel`) as `caller_rights`, derived from the same
  owner-blind role grants the lifecycle routes enforce. Purely additive:
  a new optional `CompiledEntity` property, no existing path, operation,
  or schema changed.

- User management and invitations (issue #215): 19 new paths under
  `/api/v1/users`, `/api/v1/invitations` and `/api/v1/profile` (member
  directory, invite/resend/revoke/accept lifecycle, deactivate/reactivate
  with immediate effect, sessions, force password reset, self-service
  profile) plus 15 new schemas. Purely additive: no existing path,
  operation, or schema changed. Invitation creation, resend, pending
  listing and acceptance refuse with `409
invitations_unsafe_auth_configuration` while Supabase Auth allows open
  sign-up with auto-confirm; pre-existing unconfirmed accounts additionally
  need a confirmed email to accept.
- Platform API (issue #104, slice 2): 10 new paths under
  `/api/v1/platform/...` (health, tenants + per-tenant module
  enable/disable, database module catalog, install/upgrade/uninstall as
  background jobs, job reads) plus 14 new schemas. Purely additive:
  no existing path, operation, or schema changed.
- Tree entities (issue #263): 2 new paths
  (`GET /api/v1/resource/{entity}/{id}/children|/ancestors` for entities
  declaring `tree`), the `descendant_of`/`ancestor_of` filter operators
  (with `include_self`) on list, search, aggregate and export, and an
  optional `filters` query parameter on search. Purely additive: no
  existing path, operation, or schema changed.

## 1.0 — 2026-10-31 (baseline)

First committed snapshot of the static document (slice 1). Baseline for the
breaking-change gate; not a stability promise yet.

- 46 paths: resource CRUD/bulk/search/aggregate/timeline/comments, compiled
  metadata, navigation, session, modules, settings, shares, preferences,
  theme, webhooks, inspector, customization, per-tenant OpenAPI.
- Conventions introduced alongside the baseline (see the conventions page):
  every error is `application/problem+json` with `{type, title, status}`;
  `Idempotency-Key` on resource `POST`s; `RateLimit-*` headers;
  `Deprecation`/`Sunset` opt-in; `?fields` on list and get-one; `ETag` +
  `If-None-Match` on list/get-one/metadata; `If-Match` alias for the body
  `version` on `PATCH`.
