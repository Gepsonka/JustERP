---
title: Compliance
sidebar_position: 11
---

Tenant data export (GDPR access requests and the hosted offboarding
path) and personal data anonymization. Optional module: without it
there is no export route, anonymization wizard, or retention job
(ARCHITECTURE.md §9.11, §9.12).

## What it exports (and what it leaves out)

The full export contains every row of every enabled module's tables
plus the non-entity tenant tables (customizations, deleted custom fields, module enablement,
roles and memberships, counters, invitations, notifications, print logs,
transfer jobs, webhook deliveries), the tenant row itself and its member
users. Deliberately NOT exported (listed in the manifest under
`excluded` with reasons, and pinned by test):

- `identity.user` (the auth sidecar owns identities and credentials, in
  its own identity database),
- `core.service_account_secret` (hashes of sign-in secrets),
- `core.idempotency_key` (answers kept for 7 days for repeated requests: copies
  of records that are in the export),
- `webhooks.webhook_subscription` (may carry signing secrets),
- `events.outbox` / `events.schedule_state` (transient queue state),
- `core.record`, `core.record_row` (records of entities made in the app: not covered yet).
- `core.platform_job`, `meta.installed_module` (platform-global, not tenant data).

## What it provides

- `compliance.export` — full-tenant ZIP exports and data-subject JSON
  exports (`POST /api/v1/compliance/exports`, `/{id}/run`,
  `/{id}/download`, `/{id}/cancel`), with progress, cancellation,
  short-lived (optionally one-time) download links and retention
  deletion. See [Data exports and
  anonymization](../administration/compliance.md) for the format.
- `compliance.anonymization` — dry-run preview plus irreversible
  execute (`POST /api/v1/compliance/anonymizations/preview`,
  `/execute`), with per-entity progress, cancellation, and the
  append-only `compliance.anonymization_log` audit.
- `compliance.purge_expired` — daily schedule deleting export files
  past retention and cancelling stale previews.
- `compliance.erase_kept_records` — daily schedule anonymizing the records
  that a run had to keep, such as issued invoices, when their time is over.

Tenant customizations join the full export in the config-as-code format
through a graceful `config.export` use: enabled when config_as_code is
enabled, skipped otherwise.

## The `personal_data` flag (kernel)

Fields that hold personal data carry `personal_data: true` in entity
YAML (default `false`); module patches may set it and tenant custom
fields may declare it. The metadata serves it on the compiled field
(`GET /api/v1/meta/{entity}`), and the anonymization job replaces
those values, and removes what deleted custom fields left behind. Flag names, emails, phones and addresses where
they are personal — never business keys, amounts, or ledger dimensions.

## For module authors

- Flag personal fields in your own entities with `personal_data=True` (one concern per
  module; the kernel never names this module).
- Exports read your tables through the tenant scope, so nothing special
  is needed — but keep tenant data in entity tables (never side tables
  outside the metadata) or the export cannot see it.
- If your records copy a person's details without a link field, or the law makes
  the company keep them, provide `personal_copies.<your module>`. Compliance uses
  it while your module is enabled:

  ```python
  class InvoiceCopies:
      #: Record type of the person: your record types, and the field with the person's id.
      links = {"crm.Customer": (("invoicing.SalesInvoice", "customer_id"),)}
      #: Fields that tell whose copy it is. Not the city: many people share it.
      identifying = {"invoicing.SalesInvoice": ("customer", "tax_number", "party_address_line1")}
      #: Message key in your catalog that says why records are kept.
      reason = "invoicing.retention.reason"

      async def issued(self, connection, *, tenant_id, entity, ids):
          """`{id: (number, last day to keep)}` of the issued records among `ids`; no drafts."""


  ctx.services.provide("personal_copies.invoicing", InvoiceCopies())
  ```

  Mark the copied fields `personal_data: true` as well. When the time of a kept record is
  over, a draft goes with it if it has the same value in one of the `identifying` fields.

- Anonymization only rewrites `personal_data` fields and removes the values of
  deleted custom fields, through the
  single exception in the kernel's lifecycle write hooks; ledger
  amounts and non-personal columns stay immutable by construction. If your entity stores personal data
  in free-text bodies (comments), document the gap: the job does not scrub those.
- If a table of yours that is no entity keeps copies of records (texts, payloads,
  snapshots), declare it with `keeps_copies`
  ([SDK](../authoring/sdk.md#copies-of-records-since-sdk-1270)); the job then empties
  the copies of anonymized records.
