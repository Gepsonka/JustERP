---
title: What is not available yet
sidebar_position: 10
---

JustERP is early. This page lists the things the guides above do not
cover because they are not built yet — so you never mistake a plan for a
feature. Ticket numbers refer to the JustERP issue tracker.

## Document lifecycle

- **Module-contributed action buttons** — Submit, Cancel and Amend
  work from the generic form for every submittable document type, as do
  approval-flow transitions. Extra per-module action buttons beyond the
  lifecycle are a planned extension point (ticket #273).

## Administration

- **Roles UI** — tenant admins manage roles, role and module profiles,
  User Permissions, the rights matrix, and the permission inspector from
  Access control (see [Permissions](administration/permissions.md),
  ticket #92). Still manual: inviting users by email, activating or
  deactivating them, portal users, a "view as user" preview, and share
  notifications.
- **Apps catalog UI** — tenant admins browse, enable, and disable apps
  from the in-app catalog (see [Managing modules](administration/modules.md),
  ticket #84). Installing, upgrading, and uninstalling module code has
  no UI and stays with the platform operator, through the
  [platform API](deployment/platform-api.md) or the `erp` CLI.
- **Purging a module's data** — disabling or uninstalling an app keeps
  the tenant's data. The separate, confirmed purge that removes it is
  planned and not available yet.
- **Settings in the bundled apps** — the sidebar can show a Settings
  area, but it stays hidden until an enabled app provides a settings
  page, and none of the bundled apps does yet.
- **Tenant themes** — light/dark/system is per device; per-tenant
  theming does not exist yet.

## API

- **Personal API keys** (ticket #104) — API clients use an access token
  from `GET /auth/token` (signed in through the web app's auth sidecar
  session) for now. Per-user API keys are planned; OAuth client
  credentials may follow.
- **Service accounts for unattended agents and scripts**
  ([#412](https://github.com/Gepsonka/JustERP/issues/412)) — nothing creates
  them yet and they cannot open documents. Use a separate user instead (see [AI agents](api/ai-agents.md#an-agent-that-works-unattended)).

## Data in and out

- **Reports** (#53) — there is no report builder yet. Print formats
  ([#51](modules/printing.md)) render Jinja HTML templates to PDF in the
  worker, with an editor and live preview.

## Modules

- **Sales, Purchasing, and Inventory** do not ship yet (#48, #49, #50).
  The only business module in this build is [CRM](modules/crm.md).

## Self-hosting and operations

- **Hosting, deploy-from-CI, and per-release docs versioning** are not
  decided yet and will be a separate ticket — the
  [Self-hosting](deployment/self-hosting.md) guide covers building and
  running a deployment, not where to host it or how CI publishes it.
