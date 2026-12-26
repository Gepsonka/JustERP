---
title: Upgrading
sidebar_position: 4
---

Module code upgrades are platform-wide; every tenant on the deployment gets
them. Enabling the upgraded (or newly added) module for a tenant is
separate — see [Managing modules](../administration/modules.md).

## Upgrade path

Apply new migrations and re-sync metadata (a no-op when nothing changed):

```bash
erp modules install --all          # first install: every module in dependency order
erp modules upgrade --all          # later: only what changed, same order
erp modules upgrade crm            # one module
```

Both commands take `--database-url` (or `DATABASE_URL`, the application role that owns the database).
In a compose deployment run the database upgrade with the generated
`migrate` service — never against a shared database:

```bash
docker compose run --rm migrate
```

The same operations are available as background jobs with progress over
the [platform API](platform-api.md) (`POST
/api/v1/platform/modules/{name}/install|upgrade`, then poll
`GET /api/v1/platform/jobs/{id}`) — use the CLI when the API is down,
the API when scripting.

## Localization upgrade note (issue #64)

Platform migration `0067` makes Tax Settings store “no explicit provider” as
an empty value. Its back-fill clears `simple` rows whose `created_at` equals
`modified_at` (the lazy auto-created row). The heuristic cannot recognize an
explicit **first** save of `simple` with no later edit, so such a row also
becomes empty and starts using its country pack’s suggested provider. This
limitation is documented on the column and checked by pgTAP `052`.

## Amended foreign-currency invoices (issue #436)

Before this fix, amending a cancelled invoice in a foreign currency gave a
draft in the base currency at rate 1, with the same numbers: a 100 EUR
invoice became a 100 USD one. The upgrade does not change stored invoices.
This read-only query lists the amendments whose currency or rate differs from
the invoice they were amended from:

```sql
WITH invoices AS (
    SELECT 'sales' AS kind, tenant_id, name, docstatus, deleted_at,
           currency_code, exchange_rate
    FROM invoicing.sales_invoice
    UNION ALL
    SELECT 'purchase', tenant_id, name, docstatus, deleted_at,
           currency_code, exchange_rate
    FROM invoicing.purchase_invoice
)
SELECT a.tenant_id, a.kind, a.docstatus,
       o.name AS original, o.currency_code, o.exchange_rate,
       a.name AS amendment,
       a.currency_code AS amended_currency, a.exchange_rate AS amended_rate
FROM invoices a
JOIN invoices o
  ON o.tenant_id = a.tenant_id AND o.kind = a.kind AND o.docstatus = 2
 AND starts_with(a.name, o.name || '-')
 AND substr(a.name, length(o.name) + 1) ~ '^(-[0-9]+)+$'
WHERE a.deleted_at IS NULL
  AND (a.currency_code, a.exchange_rate)
      IS DISTINCT FROM (o.currency_code, o.exchange_rate)
ORDER BY a.tenant_id, a.name;
```

`docstatus` is the amendment's: 0 draft, 1 submitted (posted to the ledger),
2 cancelled. A listed invoice is not necessarily wrong: someone may have
changed the currency or rate on purpose. An amendment made after the tenant's
base currency changed is listed too, although its new rate is correct. A wrong
amendment that was cancelled since stays listed with `docstatus` 2 and needs no
action. For a wrong one:

- **Draft:** delete it and amend the original again. If you edit it instead,
  set both the currency and the rate.
- **Submitted:** cancel the payments against it, cancel it, then amend the
  **original** again. Amending the wrong invoice would copy its wrong values.

An amended **payment** kept its rate even when the tenant's base currency had
changed since the original, and posted it against the new one. This query lists
the posted ones:

```sql
SELECT a.tenant_id, a.docstatus, o.name AS original, o.base_currency,
       a.name AS amendment, a.base_currency AS amended_base,
       a.currency_code, a.exchange_rate
FROM payments.payment_entry a
JOIN payments.payment_entry o
  ON o.tenant_id = a.tenant_id AND o.docstatus = 2
 AND starts_with(a.name, o.name || '-')
 AND substr(a.name, length(o.name) + 1) ~ '^(-[0-9]+)+$'
WHERE a.deleted_at IS NULL AND a.docstatus <> 0
  AND a.base_currency IS DISTINCT FROM o.base_currency
  AND a.currency_code <> a.base_currency
  AND a.exchange_rate = o.exchange_rate
ORDER BY a.tenant_id, a.name;
```

Cancel a wrong one and amend the **original** again. A draft amendment made
before the upgrade still holds the copied rate and does not show here: if the
base currency changed, check its rate before you submit it.

## Verify metadata after an upgrade

Compile every installed entity for every tenant; the command exits non-zero
on failure, so it fits in CI:

```bash
erp metadata compile --check
```

A tenant customization that targets something an upgrade removed does not
fail the compile — it is skipped with a warning. List those orphans so an
admin can fix or delete them:

```bash
erp metadata orphans
```

An approval workflow of a tenant is the exception. If an upgrade makes it
invalid, `erp modules upgrade` prints `APPROVALS BLOCKED` and the compile check
fails: the documents it covers cannot be submitted, cancelled or moved until a
Tenant Admin corrects or resets the workflow.

An upgrade can also change an approval workflow while documents exist. List
the documents whose lifecycle state does not match their workflow state; the
command only reads, and exits non-zero if there are any:

```bash
erp metadata workflow-states
```

## Backups

JustERP stores everything in Postgres (business tables, metadata, the
`audit.change_log`), in two databases: the main one and the identity
database (`<main>_identity`) holding the auth sidecar's identities,
sessions and signing keys. Back up and restore both together. There is no built-in
backup command: back up Postgres with your provider's tools, and always verify you can restore before an upgrade.
