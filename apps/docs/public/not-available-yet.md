---
title: What is not available yet
sidebar_position: 10
---

JustERP is early. This page lists the things the guides above do not
cover because they are not built yet — so you never mistake a plan for a
feature. Ticket numbers refer to the JustERP issue tracker.

## Document lifecycle

- **Submit, cancel, and amend** — no shipped record type uses the
  draft/submitted lifecycle yet; Customers and Companies save directly.
  Full lifecycle support, including the workflow engine, is ticket #44.

## Administration

- **Roles UI** — granting roles is not self-service yet (see
  [Permissions](administration/permissions.md)); a roles UI is ticket #92.
- **Apps catalog UI** — tenant admins browse, enable, and disable apps
  from the in-app catalog (see [Managing modules](administration/modules.md),
  ticket #84). Installing, upgrading, and uninstalling module code has
  no UI and stays with the platform operator.
- **Form-layout editor** — the Customize dialog adds data fields only;
  visually rearranging forms is ticket #41.
- **Settings in the bundled apps** — the sidebar can show a Settings
  area, but it stays hidden until an enabled app provides a settings
  page, and none of the bundled apps does yet.
- **Tenant themes** — light/dark/system is per device; per-tenant
  theming does not exist yet.

## Data in and out

- **Reports** (#53), **print formats** (#51), and **import/export** (#52)
  — the Import/Export buttons in lists are disabled placeholders, and
  there is no report builder or print rendering yet.
- **Attachments** — records have no file attachments yet (#34).

## Modules

- **Sales, Purchasing, and Inventory** do not ship yet (#48, #49, #50).
  The only business module in this build is [CRM](modules/crm.md).

## Self-hosting and operations

- **Hosting, deploy-from-CI, and per-release docs versioning** are not
  decided yet and will be a separate ticket — the
  [Self-hosting](deployment/self-hosting.md) guide covers building and
  running a deployment, not where to host it or how CI publishes it.
