---
title: JustERP user and admin guides
sidebar_position: 1
---

JustERP is a metadata-driven ERP: companies, customers, and every other
record type are defined as metadata, and one generic web app renders them
as lists and forms. If you can use one record type, you can use them all.

These guides describe what you can do in the app today — no planned
features, no invented screens. Anything that is not built yet is listed on
[What is not available yet](not-available-yet.md).

## Start here

- [Getting started](getting-started.md) — signing in, tenants, and the app
  layout.
- [Working with documents](working-with-documents.md) — lists, records,
  saving, and the activity timeline.

## For tenant admins

- [Custom fields](administration/custom-fields.md) — add tenant-only fields
  with Customize.
- [Permissions](administration/permissions.md) — roles and what each role
  can do today.
- [Managing modules](administration/modules.md) — enable or disable modules
  for your tenant.
- [Record names and history](administration/naming-and-audit.md) —
  automatic numbering and the audit trail.

## Modules

- [CRM](modules/crm.md) — customers, contacts, leads, and opportunities.
- [Sales](modules/sales.md) — quotations, sales orders, delivery notes, item prices.
- [Purchasing](modules/purchasing.md) — suppliers, purchase orders, purchase receipts.
- [Inventory](modules/inventory.md) — items, warehouses, and the stock ledger.

## Self-hosting

- [Choosing modules](deployment/choosing-modules.md) — what ships in a
  deployment.
- [Self-hosting](deployment/self-hosting.md) — `justerp.deploy.yaml`,
  `erp build`, compose, and Helm.
- [Upgrading](deployment/upgrading.md) — module upgrades and metadata
  checks.

## For module developers

- [Build a module](authoring/index.md) from its own repository, and the
  [module definition reference](authoring/definition.md).
- [Extension mechanisms](extensions/index.md) — patches, hooks,
  controllers, services, routers, jobs, slots.
- [API guide](api/index.md) and the [generated API
  reference](api-reference/index.md), built from the engine's OpenAPI
  document.
- [AI agents](api/ai-agents.md) — let an assistant work with documents
  through the MCP server.
- [Remote modules](remote-modules/index.md) and [frontend
  modules](frontend/index.md).

Contributor documentation lives in the [internal docs](/internal),
starting with the [architecture index](/internal/architecture).
