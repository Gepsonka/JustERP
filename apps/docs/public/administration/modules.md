---
title: Managing modules
sidebar_position: 3
---

Enabling modules is per tenant: turning CRM on for one tenant never affects
any other tenant. Installing and upgrading module code, by contrast, is
platform-wide and done by the platform owner (see
[Upgrading](../deployment/upgrading.md)).

## The Apps catalog

Tenant admins manage apps from the in-app catalog: the **Apps catalog**
entry in the sidebar (also in the command palette as
_Administration / Apps catalog_). The catalog lists every available
module with its per-tenant state — **Enabled**, **Disabled**, or
**Not installed** — and offers search, a category filter, and an
_Apps only_ toggle that hides technical modules.

Each app has a detail page with its description, version, dependencies,
and state. From there a tenant admin can:

- **Enable** an app — a preview first lists everything that will be
  enabled (the app plus the dependencies it needs), then confirmation
  applies it. The sidebar updates with the newly enabled app.
- **Disable** an app — the preview lists the full cascade (the app plus
  every enabled app that depends on it). When dependents exist,
  confirmation needs an explicit acknowledgement checkbox. Disabling
  hides the app from navigation and the API but keeps its data —
  nothing is deleted, and re-enabling brings it back.

A tenant's data for an app is also kept when the app is uninstalled. It is
removed only by an explicit purge, a separate step that asks for confirmation
and is recorded in the audit log; it never happens automatically and there is
no countdown after which data disappears. The purge action is planned and
not available yet.

Modules that are not installed show a note instead of an Enable button:
installing and upgrading modules is done by the platform operator.

## CLI operations

The platform owner can run the same operations from the CLI — for
example to script onboarding, or to manage installation itself:

```bash
erp tenant enable demo crm    # dependencies come along automatically
erp tenant disable demo crm  # data is kept; re-enabling restores access
```

To see the current state:

```bash
erp tenant list               # every tenant: slug, name, status
erp tenant show demo          # one tenant's modules, users, and roles
erp modules list              # available modules, versions, enabled tenants
```
