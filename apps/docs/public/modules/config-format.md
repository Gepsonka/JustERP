---
title: Configuration format reference
sidebar_position: 8
---

Reference for the configuration-as-code directory that `erp config
export` writes and `erp config apply` reads (see [Moving configuration
between environments](./config-as-code.md)). The format version
today is `1`; documents carrying another `format_version` are rejected.

## Layout

```text
acme-config/
  config.yaml          # format version, tenant, per-entity metadata hashes
  modules.yaml         # enabled modules
  roles.yaml
  role_profiles.yaml
  module_profiles.yaml
  customizations.yaml  # every layer-3 kind (§8)
  settings.yaml        # singleton documents
  webhooks.yaml        # subscriptions without secrets
```

`config.yaml` records `format_version`, the source `tenant` slug, the
`exported_at` time, the `metadata_hash` (one SHA-256 per entity over the
canonical compiled document — the same canonicalization the upgrade
gate uses) and the `kinds_present` list. Every kind file is a YAML list
of items, sorted by identifier with sorted keys, so diffs are minimal
and reviewable.

Each item carries its stable `identifier` (a natural key, never a
database id or timestamp), the `fingerprint` recorded at export (the
conflict-detection base), and the `data` mapping:

```yaml
- identifier: crm.Customer#custom_field#x_note
  fingerprint: 9f2c…
  data:
    target: crm.Customer
    kind: custom_field
    payload: { name: x_note, type: data, label: Note }
```

## Plan actions

`erp config diff` (or `POST /api/v1/config/plan`) reports one action per
item: `create` (absent in target), `update` (differs), `delete`
(present in target, absent in desired — applies only with `--prune`),
`noop` (identical), `conflict` (the target changed since the export
recorded it — re-export, merge, or re-apply with `--force`), and `skip`
(informational: orphaned targets, secrets pending).

## Kinds and identifiers

| Kind              | Source                                                       | Identifier                                                                                                                                                               |
| ----------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `modules`         | enabled `meta.tenant_module` flags                           | module name (`core` is always enabled and never disabled)                                                                                                                |
| `roles`           | `core.role` definitions                                      | role name                                                                                                                                                                |
| `role_profiles`   | `core.role_profile` + member role names                      | profile name                                                                                                                                                             |
| `module_profiles` | `core.module_profile`                                        | profile name                                                                                                                                                             |
| `customizations`  | `meta.customization`, every kind                             | `target#kind#natural-key`: field name, `field.property`, `role@permlevel`, or the view key; keyless rule sets use a fingerprint suffix and plan edits as delete + create |
| `settings`        | singleton entity documents                                   | entity key (the document name re-derives from the naming series)                                                                                                         |
| `webhooks`        | `webhooks.webhook_subscription` (optional `webhooks` module) | subscription name, plus `secret_ref: "env:VAR_NAME"`                                                                                                                     |

Validation on apply mirrors the admin endpoints for the same kind: the
tighten-only rules and the permission ceiling for overrides and rules,
the token grammar and contrast rules for themes, SSRF and event-type
checks for webhooks, installed-module checks for enablement. Hostile or
invalid input fails its kind's transaction instead of writing half a
layer. Items whose target no longer exists in the deployment are
skipped (reported, like compiler orphans) rather than failing the
layer. A workflow that is invalid in the target, for example because it locks
a field that does not exist there, fails the layer: skipping it would leave
the documents without their approvals.

A link in a settings document, the `default` of a custom link field and a
`default` override on a link field are held to the rule of a saved form: the
record exists in the target company, is not deleted, and whoever applies may
read it. `erp config apply` runs as the operator, so there only the first two
are checked. `config plan` names every link of a settings item that fails,
before anything is written. A configuration carries no records, and their ids differ from one
company to the next: create the record first and put its id in the file. A
link field and the settings value for it may come in the same file. Values that
the apply does not change are not judged again. To point an existing custom link
field at another record type, apply the new target first and its value in a
second file: a value in the same file is judged by the old target.

User assignments are never exported: `core.user_role`,
`core.user_role_profile`, `core.user_module_profile`,
`core.user_permission`, `core.doc_share` and `core."user"` rows.
