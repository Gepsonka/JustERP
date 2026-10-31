---
title: "Module catalog and activation API"
---

# Module catalog and activation API (`ARCHITECTURE.md` §9.7)

The Apps admin UI (#84) builds on four endpoints under `/api/v1/modules`.
They share the dependency closure, auto-install bridge, and cascade plans
with the CLI (`erp tenant enable` / `erp tenant disable` via
`erp_core.modules.activation`), so the UI and the CLI cannot diverge.

## Auth

Reading the catalog needs any authenticated tenant member. Enabling or
disabling needs the `Tenant Admin` role (same gate as the customization
endpoints). Install/upgrade/uninstall stay platform-admin CLI operations
until the background-job API lands — the catalog marks modules that are
not installed so the UI never offers to enable them.

## Endpoints

```http
GET  /api/v1/modules                    # catalog: every distributed module + both states
GET  /api/v1/modules/{name}             # detail: full manifest + states (404 when not distributed)
POST /api/v1/modules/{name}/enable      # {"preview": true} plans without writing
POST /api/v1/modules/{name}/disable     # {"preview": true, "force": true}
```

A catalog row carries the manifest display fields (`application`,
`category`, `summary`, `icon`), `installed` (the database state from
`meta.installed_module`), `enabled` (the tenant state from
`meta.tenant_module`), and `dependents` — the enabled modules that would
also be disabled if this one were disabled. The detail response adds
`description`, `author`, `website`, `version`, `depends`, `auto_install`,
`demo`, plus what the module provides:

- `provides_entities`: `[{key, label}]` — the union of the manifest's
  `provides.entities` (the only source for modules that are not
  installed) and the module's rows in `meta.entity` (the installed
  truth, carrying labels). Only entities the caller may read are
  returned, using the same `read`-grant check as navigation, so a
  plain member never learns entity labels they may not read.
- `provides_roles`: the manifest's `provides.roles` as-is. Roles have
  no per-module installed state (`core.role` is per tenant) and are
  assignment labels, not data.

## Enable

Enabling resolves and enables missing dependencies first, then any
`auto_install` bridge whose triggers are now all enabled. Enabling
`inventory` while `sales` is already enabled also enables the
`sales_inventory` bridge. Only modules installed in the database can be
enabled (`400` otherwise). The response is the dependency-ordered plan:

```json
{
  "requested": "inventory",
  "to_enable": ["inventory", "sales_inventory"],
  "already_enabled": ["core", "sales"],
  "applied": true
}
```

`preview: true` returns the same plan with `applied: false` and writes
nothing. Re-enabling an enabled module is a no-op success.

## Disable

Disabling keeps all data; the module can be re-enabled losslessly.
Disabling previews every enabled module that would also be disabled
(dependents plus bridges whose triggers break) and needs `force: true`
to proceed while others are affected:

```json
{
  "target": "inventory",
  "to_disable": ["inventory", "sales_inventory"],
  "unaffected": ["core", "sales"],
  "applied": true
}
```

Without `force`, a cascade returns `409` with the same plan in
`details`, so the UI can show the impact page and retry. `preview: true`
returns the plan with `applied: false`. Disabling an already-disabled
module is a no-op success. `core` is always enabled — the database
refuses any `UPDATE` that would flip its row away from `enabled`
(migrations `0025`–`0026`; row deletion stays allowed so tenant
deletion keeps working), and the API returns `400`.
