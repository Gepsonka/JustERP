---
title: Adding a configuration kind
sidebar_position: 9
---

Configuration as code (issue #106) moves tenant state as versioned YAML
through a `ConfigKind` registry in `packages/erp-core/src/erp_core/config/`.
Each new metadata surface (workflows, print formats, label templates,
reports, automation — all planned, none stored yet) becomes a kind by
adding one entry; the planner, the applier, the CLI and the API need no
change.

## The contract

A kind is a `ConfigKind` (`packages/erp-core/src/erp_core/config/model.py`):

- `name` — the key under `kinds`, e.g. `"workflows"`.
- `file` — the export file, e.g. `"workflows.yaml"`.
- `export(connection, tenant_id)` — every item as plain YAML-safe
  mappings, **sorted deterministically**, filtered by `tenant_id`
  explicitly (owner and engine connections must agree; the compiler is
  the only reader allowed to rely on RLS).
- `identifier(data)` — the stable natural key (entity plus field name,
  role name, subscription name, …). Never database ids or timestamps:
  identifiers are what make re-applying idempotent.
- `fingerprint(data)` — the content hash (`hash_canonical` in
  `canonical.py`, the same canonicalization as
  `tools/ci/upgrade_snapshot.py`). Exclude volatile columns and anything
  secret; include everything that counts as a change.
- `apply_item(ctx, data, action)` — create, update or delete one item
  for `create`/`update`/`delete`, raising `errors.ValidationError` for
  hostile input and returning `"created"`, `"updated"`, `"deleted"` or
  `"skipped: <reason>"`. Validate through the kind's normal validators
  (the same functions the admin endpoints call), never a parallel
  mechanism; skipped means "the target is gone here", never silent loss.

Then add the name to `KIND_ORDER` in `kinds.py` (dependencies first:
roles before the profiles that bundle them, customizations before
settings) and to the `kinds` properties in `schemas/config.schema.json`.

## Rules the registry enforces for you

- Two rows may share a natural key: `identify()` disambiguates with a
  fingerprint suffix on both sides of a plan, so matching stays stable.
- Orphaned targets (the deployment no longer has the entity, field or
  view) skip with a reason instead of failing the layer; mirror
  `find_orphan_reason` so apply skips exactly what the upgrade hook
  flags.
- Per-user rows are data, never configuration: memberships, profile
  assignments, user permissions, shares and users stay out of every kind.
- Secrets travel as `env:VAR_NAME` references resolved by
  `resolve_secret()` (explicit map, then the environment); values never
  appear in exports, plans, reports, logs or errors.

## Tests and docs

Extend the shared desired state in
`packages/erp-core/tests/test_config_as_code.py` so the new kind joins
the acceptance proof (empty-tenant hash equality, re-apply no-op), add
the kind to the format reference
(`apps/docs/public/administration/config-format.md`), and mention it in
the admin guide when operators see it.
