---
title: Adding a configuration kind
sidebar_position: 9
---

Configuration as code (issue #106) moves tenant state as versioned YAML
through a `ConfigKind` registry owned by the kernel
(`packages/erp-core/src/erp_core/config_kinds/`). The export/plan/apply
engine, the `/api/v1/config` endpoints, the `erp config` commands and
`schemas/config.schema.json` live in the optional `config_as_code`
module (`modules/config_as_code/`, package `erp_config_as_code`).
Each new metadata surface (workflows, print formats, label templates,
reports, automation — all planned, none stored yet) becomes a kind by
adding one entry; the planner, the applier, the CLI and the API need no
change.

## Kernel kinds and module kinds

Kinds for kernel-owned objects (roles, profiles, customizations,
settings, the enabled-modules list) live in
`packages/erp-core/src/erp_core/config_kinds/kinds.py` and register at
import. A kind for a module-owned object (webhook subscriptions today,
notifications next) lives in its own module — see
`modules/webhooks/src/erp_webhooks/config_kind.py` — and registers
through the same interface so it works whenever `config_as_code` is
present and stays unused otherwise:

- Declare the contribution in the module class:
  `config_kinds = (WEBHOOKS_KIND,)` (see `Module.config_kinds` in
  `packages/erp-core/src/erp_core/modules/registration.py`).
  `register_modules` picks it up at startup with module attribution; a
  taken name fails fast.
- Declare the relationship in `module.yaml` so the build degradation
  report names it:
  `uses: [{feature: config.kinds, fallback: skip, ...}]` (`config.kinds`
  is a kernel-provided feature, so this never degrades — it documents
  that the contribution is only used when `config_as_code` is built in).

## The contract

A kind is a `ConfigKind` (`packages/erp-core/src/erp_core/config_kinds/model.py`):

- `name` — the key under `kinds`, e.g. `"workflows"`.
- `file` — the export file, e.g. `"workflows.yaml"`.
- `export(connection, tenant_id)` — every item as plain YAML-safe
  mappings, **sorted deterministically**, filtered by `tenant_id`
  explicitly (owner and engine connections must agree; the database does
  not filter by tenant).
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
- `check_item(ctx, data)` (optional) — refuse in the dry run what no
  apply could accept, by raising `errors.ValidationError`. It only reads,
  and leaves alone whatever an earlier layer of the same apply may still
  change. `apply_item` checks the same again.

Then add the name to the engine order (kernel kinds in
`packages/erp-core/src/erp_core/config_kinds/kinds.py`, contributed
kinds sort after by name in
`packages/erp-core/src/erp_core/config_kinds/registry.py`) and to the
`kinds` properties in
`modules/config_as_code/schemas/config.schema.json`.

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
  appear in exports, plans, reports, logs or errors. The variable name
  must start with one of the allowed prefixes (`SECRET_ENV_PREFIXES`,
  `WEBHOOK_SECRET_` by default; pass `env_prefixes=` for a kind with its
  own): the process environment of the API holds platform secrets on a
  hosted service, so a reference to `DATABASE_URL` or a service key is
  refused, never resolved.

## Tests and docs

Extend the shared desired state in
`modules/config_as_code/tests/test_config_as_code_engine.py` so the new
kind joins the acceptance proof (empty-tenant hash equality, re-apply
no-op), add the kind to the format reference
(`apps/docs/public/modules/config-format.md`), and mention it in the
admin guide when operators see it.
