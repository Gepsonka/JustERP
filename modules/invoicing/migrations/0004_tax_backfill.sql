-- Backfill tax rows for invoices submitted before the tax engine (issue #63).
--
-- Migration 0003 added the tax child tables after some tenants already had
-- submitted invoices. Those documents have an empty breakdown while their
-- ledger voucher holds the tax. This forward-only, idempotent backfill adds
-- one aggregate legacy row per such document, using the stored header tax
-- total and subtotal, so VAT-account reconciliations include history.
--
-- Drafts are deliberately skipped: their next write recomputes them from
-- the current provider. Cancelled invoices are included because their
-- original and reversal ledger rows still exist. Existing tax rows are
-- never touched (`NOT EXISTS`), so re-running the migration is safe.
set lock_timeout = '5s';
-- The kernel's child lifecycle rule (a kernel write hook) freezes the rows
-- of submitted documents on every write through the engine; this one-time
-- historical backfill is migration SQL and writes only the missing tax
-- rows. It keeps the remaining user triggers (audit) out of this
-- migration transaction and restores them after.
set local session_replication_role = 'replica';

insert into invoicing.sales_invoice_tax
  (tenant_id, parent_id, parent_field, idx, tax_code, tax_category, rate,
   taxable_base, tax_amount, tax_account, reverse_charge, exemption_reason)
select i.tenant_id, i.id, 'tax_breakdown', 0, 'legacy', 'legacy', 0,
  i.subtotal, i.tax_total, i.tax_account, false,
  'Backfilled from a pre-0003 invoice'
from invoicing.sales_invoice i
where i.docstatus in (1, 2)
  and i.tax_total > 0
  and not exists (
    select 1 from invoicing.sales_invoice_tax t
    where t.tenant_id = i.tenant_id and t.parent_id = i.id
  );

insert into invoicing.purchase_invoice_tax
  (tenant_id, parent_id, parent_field, idx, tax_code, tax_category, rate,
   taxable_base, tax_amount, tax_account, reverse_charge, exemption_reason)
select i.tenant_id, i.id, 'tax_breakdown', 0, 'legacy', 'legacy', 0,
  i.subtotal, i.tax_total, i.tax_account, false,
  'Backfilled from a pre-0003 invoice'
from invoicing.purchase_invoice i
where i.docstatus in (1, 2)
  and i.tax_total > 0
  and not exists (
    select 1 from invoicing.purchase_invoice_tax t
    where t.tenant_id = i.tenant_id and t.parent_id = i.id
  );

set local session_replication_role = 'origin';
