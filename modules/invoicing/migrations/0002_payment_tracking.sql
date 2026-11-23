-- Invoice payment tracking (issue #61, ARCHITECTURE.md §20).
--
-- Payments maintain the invoice's outstanding amount server-side and
-- move its status through Unpaid <-> Partially Paid <-> Paid. The column
-- is read-only in metadata: only the invoicing service, called by the
-- optional payments module in the same transaction that posts the
-- payment voucher, ever writes it. The status CHECK is extended with
-- Partially Paid without editing the applied 0001 migration (module
-- migrations are checksummed and forward-only).
--
-- Expand-only: the column has a default, so old replicas keep working
-- while the new one rolls out. Existing submitted invoices start fully
-- outstanding; drafts and cancelled invoices carry zero.

set lock_timeout = '5s';

alter table invoicing.sales_invoice
  add column if not exists outstanding_amount numeric not null default 0;

update invoicing.sales_invoice
  set outstanding_amount = case when docstatus = 1 then grand_total else 0 end
  where outstanding_amount = 0;

alter table invoicing.sales_invoice
  drop constraint if exists ck_sales_invoice_outstanding,
  add constraint ck_sales_invoice_outstanding check (
    invoicing.is_finite_amount(outstanding_amount)
    and outstanding_amount >= 0
    and outstanding_amount <= grand_total
    and outstanding_amount < 10000000000000000),
  drop constraint if exists ck_sales_invoice_status,
  add constraint ck_sales_invoice_status
    check (status in ('Draft', 'Unpaid', 'Partially Paid', 'Paid', 'Cancelled'));

alter table invoicing.purchase_invoice
  add column if not exists outstanding_amount numeric not null default 0;

update invoicing.purchase_invoice
  set outstanding_amount = case when docstatus = 1 then grand_total else 0 end
  where outstanding_amount = 0;

alter table invoicing.purchase_invoice
  drop constraint if exists ck_purchase_invoice_outstanding,
  add constraint ck_purchase_invoice_outstanding check (
    invoicing.is_finite_amount(outstanding_amount)
    and outstanding_amount >= 0
    and outstanding_amount <= grand_total
    and outstanding_amount < 10000000000000000),
  drop constraint if exists ck_purchase_invoice_status,
  add constraint ck_purchase_invoice_status
    check (status in ('Draft', 'Unpaid', 'Partially Paid', 'Paid', 'Cancelled'));

create index if not exists ix_sales_invoice_outstanding
  on invoicing.sales_invoice (tenant_id, status, outstanding_amount)
  where docstatus = 1 and outstanding_amount > 0;
create index if not exists ix_purchase_invoice_outstanding
  on invoicing.purchase_invoice (tenant_id, status, outstanding_amount)
  where docstatus = 1 and outstanding_amount > 0;
