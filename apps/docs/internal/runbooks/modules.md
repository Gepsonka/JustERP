---
title: "Runbook: modules"
sidebar_position: 1
---

# Runbook: module install and upgrade

Module operations run through the `erp modules` CLI (verified via
`erp modules --help`). Every command accepts `--database-url` (or the
`DATABASE_URL` env var, platform owner) and is idempotent — rerunning a
completed install or upgrade is a no-op.

## Inspect

```bash
uv run erp modules list                    # name, version, installed state, enabled tenants
uv run erp modules list --database-url <url>
```

## Install

```bash
uv run erp kernel sync                       # kernel first: Company, Comment, settings
uv run erp modules install crm
uv run erp modules install --all           # everything in dependency order
uv run erp modules install --all --repo-root /tmp/old-release  # modules from another checkout/export
```

`--repo-root` (or the `JUSTERP_REPO_ROOT` env var) points discovery at a
different repository root instead of the current checkout, for manually
installing another checkout's modules with this checkout's engine. The
previous-release upgrade flow instead runs the _old_ tree's own installer
(`uv run --project <export> erp modules install --all`) in a subprocess,
because only the old engine matches the old schema; see the [upgrade
tests](../contributing/upgrade-tests.md).

Kernel sync (`erp kernel sync`) upserts the kernel's own entities (Company, Comment, UserViewSettings) without touching `meta.installed_module`. Install applies the module's `migrations/*.sql` in filename order (recorded
with SHA-256 checksums in `meta.module_migrations` — see the
[migrations runbook](migrations.md)) and then syncs its YAML metadata into
`meta.*`. It verifies checksums for **all** targeted modules before applying
anything, so a tampered file aborts the whole run instead of half-applying.

## Upgrade

```bash
uv run erp modules upgrade crm            # new migrations + re-sync metadata
uv run erp modules upgrade --all
```

`--all` follows `depends_on` and `auto_install` bridges from each
`module.yaml`, so an upgrade pulls in newly required modules. There is no
`--check` flag: destructive-statement detection is planned
([§9.6](/root/ARCHITECTURE#96-versioning-rules)) but not implemented —
review drops, renames, and type changes by hand and follow expand/contract.

After the version moves, `Module.on_upgrade(tenant_ctx, from_version)`
runs for every tenant that has the module enabled, one transaction per
tenant. The CLI and the Platform API upgrade job report per-tenant
success or failure and keep going after one tenant fails; a failing
tenant rolls back only its own transaction (hooks are idempotent by
contract, so a retry is safe). The job log names each tenant slug with
its old → new version or its error.

### Custom field name collisions

If an upgrade adds a base field with the same name as a tenant's custom
field, compilation fails loud, naming the field — the base value never
silently overwrites tenant data. Rename on one side via expand/contract
(add the new name, migrate, drop the old one) and re-run the upgrade. The
[upgrade tests](../contributing/upgrade-tests.md) pin this behaviour.

The same fail-loud rule covers layout elements: if an upgrade removes a
view element a tenant `view_patch` targets while the view itself lives on,
compilation fails naming the element (element ids are stable public API,
[§9.6](/root/ARCHITECTURE#96-versioning-rules)). Removing a whole view or
entity field instead orphans the customization, which is reported and
skipped — the tenant keeps working. A previous-release run that hits a
removed element fails red with the element named: restore the element id
or update the customization, then re-run.

## Enable and disable for a tenant

```bash
uv run erp tenant enable demo crm          # dependencies and auto-install bridges first
uv run erp tenant enable demo crm --preview # show the ordered plan, change nothing
uv run erp tenant disable demo crm --preview # show the cascade, change nothing
uv run erp tenant disable demo crm --force   # also disable dependents and broken bridges
```

Enable resolves and enables missing dependencies first (so enabling
`inventory` while `sales` is already enabled also enables the
`sales_inventory` bridge), and refuses modules that are not installed in
the database. Disable previews every enabled module that would also be
disabled — dependents plus `auto_install` bridges whose triggers break —
and needs `--force` to proceed while others are affected. Both refuse
`core`: it is always enabled, refused by the planner as well as by the
database backstop (migrations `0025`–`0026` refuse any `UPDATE` that would
flip a tenant's `core` row away from `enabled`; row deletion stays
possible so tenant deletion and flag cleanup keep working). Disabling keeps the tables and
rows, so re-enabling restores access losslessly. The same plans back the
[module catalog API](../api/modules.md) the Apps UI (#84) builds on.

## Uninstall (planned)

There is no `erp modules uninstall` command yet. Per
[§9.7](/root/ARCHITECTURE#97-apps-odoo-style-module-management), the rule
will be: only the platform owner uninstalls, only when no tenant has the
module enabled, and tenant data is exported before anything is removed. Until
the command exists, do not hand-delete module tables — export first, and treat
the operation as irreversible.
