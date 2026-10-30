# Runbook: tenant operations

Tenant commands run through `erp tenant` (verified via `erp tenant --help`).
Every command accepts `--database-url` (or `DATABASE_URL`, platform owner).

## Create

```bash
uv run erp tenant create demo --admin-email admin@example.com --with-sample-data
```

- `tenant` is the slug (lowercase, no spaces); `--admin-email` is **required**
  (the root `README.md` one-liner omits it — see the contributor guide's
  [open questions](../README.md#open-questions)).
- `--with-sample-data` seeds the demo dataset. Seeding is recorded in
  `meta.tenant_sample_seed` and runs once per tenant; rerunning the command
  does not duplicate data. It needs `ENGINE_DATABASE_URL` (the ERP engine
  role) in addition to `DATABASE_URL`.
- Tenant slugs are idempotent keys: creating an existing slug reports the
  existing tenant instead of duplicating it.

## Inspect

```bash
uv run erp tenant list                     # every tenant: slug, name, status
uv run erp tenant show demo                # modules, users, roles for one tenant
```

`show` is the first thing to run when a tenant reports a problem: it tells
you which modules are enabled and which roles exist before you touch anything.

## Enable and disable modules

```bash
uv run erp tenant enable demo crm          # dependencies and auto-install bridges first
uv run erp tenant disable demo crm        # data is kept; re-enable restores access
```

Enable/disable is per tenant and never affects other tenants. See the
[modules runbook](modules.md) for install/upgrade, which is platform-wide.

## Delete (planned)

There is no `erp tenant delete` command yet. Per
[§9.7](../../../ARCHITECTURE.md#97-apps-odoo-style-module-management),
tenant-admin-initiated removal exports the tenant's data first and is subject
to a retention window before anything is destroyed. Until the command exists,
tenant removal is a manual, platform-owner-only operation: export, verify the
export, then delete — in that order.
