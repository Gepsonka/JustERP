---
title: CRM module
---

Implementation notes for the optional first-party CRM module
(`modules/crm/`, `ARCHITECTURE.md` §9.11, issue #47). The public
[user and admin guide](/modules/crm) describes what the module
does; this page describes how it is built and the contracts later
changes must keep.

## Layout

- `module.yaml` — manifest: version, `frontend_package`
  (`@justerp/module-crm`), `provides.features: [crm.lead_conversion, crm.customers]`,
  navigation for the four record types. No `depends` at all (the kernel is implicit), no
  `uses`: the country code stays a plain text field until the optional
  masterdata module exists.
- `src/erp_crm/service.py` — `crm.customers` for other modules: `names` is
  internal and applies no rights, `billing_details` reads the customer and the
  billing address as the caller.
- `metadata/entities/` — `Customer`, `Contact`, `Address`, `Lead`,
  `Opportunity`. All tenant-scoped with the engine's standard fields;
  ownership is the standard `owner_id` column (no link field: there is
  no User entity to target).
- `metadata/views/` — list plus form for every entity; kanban for Lead
  (by `status`) and Opportunity (by `stage`). Element ids are stable:
  the 0.2.0 Customer ids are kept and new fields only append new ids.
- `metadata/permissions.yaml` — Tenant Admin holds everything; Sales
  Manager holds the full sales set; Sales User reads and creates
  everything but writes only owned rows (`if_owner`, one row per
  entity). Tenants may only tighten these grants.
- `migrations/` — `0001_init.sql`, generated from the entity metadata by
  `erp db revision crm` ([ADR 0013](../adr/0013-generated-module-schemas.md)).
  Links between CRM records are foreign keys: a customer that contacts,
  addresses, leads or opportunities link to cannot be deleted (409).
- `demo/` — `customers.yaml` plus `leads.yaml`. Conversion targets are
  deliberately not static data: link columns need runtime UUIDs the
  loader cannot know, so demos seed leads and conversions create the
  rest.
- `frontend/` — `@justerp/module-crm`: the `ConvertLeadPanel` slot
  component on `crm.Lead.form.footer` (rendered by the kernel form, no
  kernel change).

## Conversion route

`POST /api/v1/m/crm/leads/{id}/convert` (`erp_crm.api`):

- Gates on the `read` grant for `crm.Lead`; the lead loads through the
  generic read (record rules apply, so another tenant's lead is a 404).
- Judges the `write` grant against the loaded document (`can(..., doc)`):
  owner-only writers convert only their own leads (403 otherwise).
- Writes every record through the single write path
  (`create_document`/`patch_document` in one request transaction), so
  per-entity `create` grants, range/select validation, the audit trail
  and the outbox behave exactly like the generic API. A failure rolls
  the whole conversion back.
- Stamps `status = Qualified` plus the `converted_*` links on the lead.
  A lead with `converted_opportunity` set refuses reconversion with a
  409 whose `details` carry the opportunity, customer and contact ids.
- The request body renames the created records, sets amount/currency/
  close date/probability, skips customer or contact creation, or links
  an existing customer via `customer_id` (tenant-scoped read, 404
  across tenants).

## Testing

- `modules/crm/tests/` — conversion (happy path, idempotency,
  cross-tenant 404, owner matrix, option validation, audit),
  tenant isolation and validation of every entity, the re-install
  contract (re-running the checksummed migrations plus the YAML sync
  changes nothing), and the metadata/manifest shape
  (pure). The Sales User `if_owner` split is asserted per entity.
- `modules/crm/frontend/tests/` — definition plus panel behaviour with
  stubbed `fetch` (the module package stays dependency-free; MSW lives
  in the web app only).
- `apps/web/e2e/crm-convert.spec.ts` — hermetic convert and
  already-converted states at 1280/375 px in light and dark.
- `db/tests/031_crm_test.sql` — pgTAP: composite tenant
  keys, primary-contact uniqueness and the enum/range checks per
  table.

## Upgrade notes

`0002` backfills `customer.kind` to `Company` and adds only nullable
columns or defaulted ones, so POC rows survive untouched. The Customer
`status` choices are unchanged. Adding a select choice later means a
new check-constraint migration (expand/contract): never edit `0001` or
`0002`.
