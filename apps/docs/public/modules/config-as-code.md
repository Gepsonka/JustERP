---
title: Moving configuration between environments
sidebar_position: 7
---

Tenant configuration — custom fields, form layouts, roles and profiles,
settings, webhooks and enabled modules — moves between deployments
(dev → staging → production) as reviewable YAML, through the API or the
`erp` command. Export from staging, review the diff, apply to
production: setups become repeatable instead of click-ops that nobody
wrote down.

Configuration as code ships in the optional `config_as_code` module
(`standard` includes it; `minimal` has no `erp config` commands and no
config endpoints). A tenant that has not enabled the module has no
config routes — they answer `404` exactly like an unknown path.

Only **Tenant Admins** can export or apply: the tenant always comes from
your login, so you can never export or overwrite another tenant.

## The round trip

```bash
# On staging: export to a directory (config.yaml + one file per kind).
erp config export --tenant acme-staging --dir ./acme-config

# Review what would change in production (dry run, never writes).
erp config diff --tenant acme-prod --dir ./acme-config

# Apply. One transaction per kind: a failure rolls back its own kind
# and stops, reporting what was applied.
erp config apply --tenant acme-prod --dir ./acme-config
```

`apply --dry-run` prints the plan without writing; `--force` overwrites
items production changed since the export (otherwise they report
`CONFLICT` and the apply stops); `--prune` also deletes production
items the export does not contain (without it, extras are only
reported). Re-applying the same export is a no-op.

The same flow exists over the public API (`GET /api/v1/config/export`,
`POST /api/v1/config/plan`, `POST /api/v1/config/apply`), which takes
and returns the merged document (the directory's files combined into one
JSON body). The CLI drives the engine library directly today because API
clients have no authentication yet; the plan format is identical, so
switching the CLI to the API later changes no behaviour.

## Secrets

Secrets are never exported. A webhook subscription carries a reference
such as `secret_ref: "env:WEBHOOK_SECRET_ORDERS_HOOK"` instead, resolved
from the **target** environment when you plan or apply. The variable
name must start with `WEBHOOK_SECRET_` (any other name is refused, so a
configuration can never read an unrelated variable of the server). A
missing variable fails the plan before anything writes:

```bash
export WEBHOOK_SECRET_ORDERS_HOOK="$(vault read -field secret ...)"
erp config apply --tenant acme-prod --dir ./acme-config
# or pass one value on the command line (never printed back):
erp config apply --tenant acme-prod --dir ./acme-config \
  --secret WEBHOOK_SECRET_ORDERS_HOOK=...
```

The server encrypts these secrets with its own key, so `erp config apply` needs the same
`JUSTERP_WEBHOOK_SECRET_KEY` as the API and the worker (see
[The server's key](../administration/webhooks.md#the-servers-key)). In a generated
Compose file the `migrate` service has it. Without the key the command ends with an error
that names the variable, before it stores a webhook.

Applying never overwrites an existing subscription secret: creates
provision from the target's store, and updates adopt the target value
only when the subscription has no secret yet. Rotate secrets from the
Webhooks panel as usual.

A file that changes the type of a custom field, or brings a deactivated one back
with another type, is applied only when no record of the tenant has a value in
it. Otherwise the apply stops with the number of records; clear the old values
under [Custom fields](../administration/custom-fields.md) first. A file that does not say `personal_data` leaves
that mark on a field as it is; only `personal_data: false` takes it off.

## What travels, and what does not

Exported: every customization layer (custom fields, property overrides,
view patches, naming overrides, permission and record rules, the tenant
theme), role definitions, role profiles and module profiles, singleton
settings documents, webhook subscriptions (without secrets), and enabled
modules. User assignments are **data, not configuration** and stay out:
memberships, profile assignments, per-user permissions and document
shares are never copied to another tenant.

Workflows, print formats, label templates, reports and automation do not
exist yet as metadata; their stored rows already round-trip through
exports and become first-class kinds as they land.

The [configuration format reference](./config-format.md) documents the
directory layout, the conflict rules and every kind's stable identifier.
