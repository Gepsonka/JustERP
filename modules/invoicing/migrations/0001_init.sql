-- Invoicing module storage (issue #60, ARCHITECTURE.md §20).
--
-- Strict absence: everything the optional `invoicing` module needs lives
-- here in its own migration under schema `invoicing` — never in the
-- platform migrations. SalesInvoice and PurchaseInvoice (+ their item line child
-- tables) are submittable
-- documents; submitting posts a balanced general-ledger voucher through
-- the accounting posting service and cancelling appends reversals.
-- InvoiceSettings is the per-tenant singleton holding the default
-- posting accounts and the base currency.
--
-- Forward-only: created through `core.create_entity_table` so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.
-- No foreign keys to other modules' tables: Sales, Purchasing, CRM and
-- Inventory are optional feature dependencies (§9.12), so invoice lines
-- keep their source references as plain UUID text (the engine refuses
-- links at child rows anyway) and the party/item as plain display names
-- with an optional id. The only links are to `accounting.Account`,
-- which is a hard dependency of this module.

set lock_timeout = '5s';

create schema if not exists invoicing;

-- Finiteness predicate for the money columns below (NaN defeats every
-- comparison it touches). IMMUTABLE so CHECK constraints may use it.
create or replace function invoicing.is_finite_amount(value numeric)
returns boolean language sql immutable as $$
  select value <> 'NaN'::numeric
    and value < 'Infinity'::numeric
    and value > '-Infinity'::numeric
$$;

revoke all on function invoicing.is_finite_amount(numeric)
  from public, anon, authenticated;

-- CHECK constraints evaluate as the calling role, so the engine needs
-- execute rights (trigger functions need none).
grant execute on function invoicing.is_finite_amount(numeric) to erp_engine;

-- Invoice settings: one document per tenant holding the base currency
-- and the default posting accounts. Every field is optional in the
-- database: the submit path falls back to the seeded chart's account
-- types and refuses with a clear error when neither a configured nor a
-- fallback account exists (no ledger posting without an account).
select core.create_entity_table('invoicing', 'invoice_settings', false);

alter table invoicing.invoice_settings
  add column base_currency text not null default 'USD',
  add column receivable_account uuid,
  add column income_account uuid,
  add column tax_payable_account uuid,
  add column payable_account uuid,
  add column expense_account uuid,
  add column tax_receivable_account uuid;

select core.make_singleton('invoicing', 'invoice_settings');

-- Sales Invoice: the customer-facing receivable document. Party, source
-- order/delivery and currency stay plain data so the module works in a
-- build without the optional CRM, Sales and Inventory modules (the
-- ledger's party fields are plain data too). `status` is server-managed
-- and moves through submit/cancel (Draft -> Unpaid, Cancelled); the
-- `Paid` value is reserved for the payments ticket (#61).
select core.create_entity_table('invoicing', 'sales_invoice', false);

alter table invoicing.sales_invoice
  add column customer text not null,
  add column customer_id text,
  add column posting_date date not null,
  add column due_date date
    constraint ck_sales_invoice_due_date check (due_date is null or due_date >= posting_date),
  add column currency_code text not null default 'USD',
  add column exchange_rate numeric
    constraint ck_sales_invoice_rate check (exchange_rate is null or exchange_rate > 0),
  add column base_currency text not null default 'USD',
  add column status text not null default 'Draft'
    constraint ck_sales_invoice_status
    check (status in ('Draft', 'Unpaid', 'Paid', 'Cancelled')),
  add column sales_order text,
  add column delivery_note text,
  add column source_reference text,
  add column tax_account uuid,
  add column subtotal numeric not null default 0
    constraint ck_sales_invoice_subtotal check (
      invoicing.is_finite_amount(subtotal) and subtotal >= 0 and subtotal < 10000000000000000),
  add column tax_total numeric not null default 0
    constraint ck_sales_invoice_tax_total check (
      invoicing.is_finite_amount(tax_total) and tax_total >= 0 and tax_total < 10000000000000000),
  add column grand_total numeric not null default 0
    constraint ck_sales_invoice_grand_total check (
      invoicing.is_finite_amount(grand_total)
      and grand_total >= 0 and grand_total < 10000000000000000),
  add column remarks text;

create index if not exists ix_sales_invoice_customer
  on invoicing.sales_invoice (tenant_id, customer);
create index if not exists ix_sales_invoice_posting_date
  on invoicing.sales_invoice (tenant_id, posting_date desc);
create index if not exists ix_sales_invoice_sales_order
  on invoicing.sales_invoice (tenant_id, sales_order)
  where sales_order is not null;
create index if not exists ix_sales_invoice_delivery_note
  on invoicing.sales_invoice (tenant_id, delivery_note)
  where delivery_note is not null;

-- Sales Invoice lines: a child table (`is_child`), written only through
-- the parent's `lines` field and frozen once the parent submits. Items
-- and source line links are plain data for the same reason as above;
-- `income_account` optionally overrides the settings default per line.
select core.create_entity_table('invoicing', 'sales_invoice_line', true);

alter table invoicing.sales_invoice_line
  add column item text not null,
  add column item_id text,
  add column qty numeric not null
    constraint ck_sales_invoice_line_qty check (
      invoicing.is_finite_amount(qty) and qty > 0 and qty < 10000000000000000),
  add column rate numeric not null default 0
    constraint ck_sales_invoice_line_rate check (
      invoicing.is_finite_amount(rate) and rate >= 0 and rate < 10000000000000000),
  add column amount numeric not null default 0
    constraint ck_sales_invoice_line_amount check (
      invoicing.is_finite_amount(amount) and amount >= 0 and amount < 10000000000000000),
  add column income_account uuid,
  add column tax_rate numeric not null default 0
    constraint ck_sales_invoice_line_tax_rate check (
      invoicing.is_finite_amount(tax_rate) and tax_rate >= 0 and tax_rate <= 100),
  add column sales_order_line text,
  add column delivery_note_line text;

create index if not exists ix_sales_invoice_line_item
  on invoicing.sales_invoice_line (tenant_id, item_id)
  where item_id is not null;
create index if not exists ix_sales_invoice_line_order_line
  on invoicing.sales_invoice_line (tenant_id, sales_order_line)
  where sales_order_line is not null;
create index if not exists ix_sales_invoice_line_delivery_line
  on invoicing.sales_invoice_line (tenant_id, delivery_note_line)
  where delivery_note_line is not null;

-- Purchase Invoice: the supplier-facing payable document, mirroring the
-- sales shape. Purchase invoices debit the configured expense account
-- (or a line's own expense account) and the tax receivable account;
-- stock valuation is deliberately out of scope until the ledger carries
-- item values (documented in the authoring guide).
select core.create_entity_table('invoicing', 'purchase_invoice', false);

alter table invoicing.purchase_invoice
  add column supplier text not null,
  add column supplier_id text,
  add column posting_date date not null,
  add column due_date date
    constraint ck_purchase_invoice_due_date check (due_date is null or due_date >= posting_date),
  add column currency_code text not null default 'USD',
  add column exchange_rate numeric
    constraint ck_purchase_invoice_rate check (exchange_rate is null or exchange_rate > 0),
  add column base_currency text not null default 'USD',
  add column status text not null default 'Draft'
    constraint ck_purchase_invoice_status
    check (status in ('Draft', 'Unpaid', 'Paid', 'Cancelled')),
  add column purchase_order text,
  add column purchase_receipt text,
  add column source_reference text,
  add column tax_account uuid,
  add column subtotal numeric not null default 0
    constraint ck_purchase_invoice_subtotal check (
      invoicing.is_finite_amount(subtotal) and subtotal >= 0 and subtotal < 10000000000000000),
  add column tax_total numeric not null default 0
    constraint ck_purchase_invoice_tax_total check (
      invoicing.is_finite_amount(tax_total) and tax_total >= 0 and tax_total < 10000000000000000),
  add column grand_total numeric not null default 0
    constraint ck_purchase_invoice_grand_total check (
      invoicing.is_finite_amount(grand_total)
      and grand_total >= 0 and grand_total < 10000000000000000),
  add column remarks text;

create index if not exists ix_purchase_invoice_supplier
  on invoicing.purchase_invoice (tenant_id, supplier);
create index if not exists ix_purchase_invoice_posting_date
  on invoicing.purchase_invoice (tenant_id, posting_date desc);
create index if not exists ix_purchase_invoice_purchase_order
  on invoicing.purchase_invoice (tenant_id, purchase_order)
  where purchase_order is not null;
create index if not exists ix_purchase_invoice_purchase_receipt
  on invoicing.purchase_invoice (tenant_id, purchase_receipt)
  where purchase_receipt is not null;

-- Purchase Invoice lines: the same child shape as the sales side, with
-- `expense_account` as the per-line default override and a per-line tax
-- rate on the document's tax account.
select core.create_entity_table('invoicing', 'purchase_invoice_line', true);

alter table invoicing.purchase_invoice_line
  add column item text not null,
  add column item_id text,
  add column qty numeric not null
    constraint ck_purchase_invoice_line_qty check (
      invoicing.is_finite_amount(qty) and qty > 0 and qty < 10000000000000000),
  add column rate numeric not null default 0
    constraint ck_purchase_invoice_line_rate check (
      invoicing.is_finite_amount(rate) and rate >= 0 and rate < 10000000000000000),
  add column amount numeric not null default 0
    constraint ck_purchase_invoice_line_amount check (
      invoicing.is_finite_amount(amount) and amount >= 0 and amount < 10000000000000000),
  add column expense_account uuid,
  add column tax_rate numeric not null default 0
    constraint ck_purchase_invoice_line_tax_rate check (
      invoicing.is_finite_amount(tax_rate) and tax_rate >= 0 and tax_rate <= 100),
  add column purchase_order_line text,
  add column purchase_receipt_line text;

create index if not exists ix_purchase_invoice_line_item
  on invoicing.purchase_invoice_line (tenant_id, item_id)
  where item_id is not null;
create index if not exists ix_purchase_invoice_line_order_line
  on invoicing.purchase_invoice_line (tenant_id, purchase_order_line)
  where purchase_order_line is not null;
create index if not exists ix_purchase_invoice_line_receipt_line
  on invoicing.purchase_invoice_line (tenant_id, purchase_receipt_line)
  where purchase_receipt_line is not null;
