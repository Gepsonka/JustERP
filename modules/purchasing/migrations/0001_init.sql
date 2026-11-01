-- Purchasing module storage (issue #49, ARCHITECTURE.md §6).
--
-- Strict absence: everything the optional `purchasing` module needs
-- lives here in its own migration under schema `purchasing` — never in
-- the platform migrations. Supplier, Purchase Order (+ its child
-- PurchaseOrderLine) and Purchase Receipt (+ its child
-- PurchaseReceiptLine) are ordinary metadata-driven entities behind the
-- module's approval workflow and receipt-posts-stock flow.
--
-- Money is server-side: the order hooks recompute every line `amount`
-- and the header totals from qty/rate/tax on each write, so the
-- columns below carry plain defaults and no client value survives.
-- `supplier` on the order is nullable at the database level but
-- required in metadata: the API refuses orders without one, while the
-- sample-data loader (raw SQL, no link resolution) seeds a lineless
-- draft order the app completes. `purchase_order_line` on receipt
-- lines is the source order line's id as text: links may not target
-- child tables, so the receipt submit hook checks it instead.
--
-- Forward-only: created through `core.create_entity_table` so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.

create schema if not exists purchasing;

-- Supplier: the business key is the name (unique per tenant;
-- soft-deleted rows stay out so re-adding a removed name never
-- conflicts).
select core.create_entity_table('purchasing', 'supplier', false);

alter table purchasing.supplier
  add column supplier_name text not null,
  add column tax_id text,
  add column email text,
  add column phone text,
  add column payment_terms integer,
  add column currency_code text not null default 'USD',
  add column disabled boolean not null default false;

create unique index if not exists uq_supplier_tenant_id_name
  on purchasing.supplier (tenant_id, supplier_name)
  where deleted_at is null;

-- Purchase Order: the submittable approval document. `status` is the
-- fulfillment state the receipt flow maintains; the totals default to
-- zero until the order hooks compute them from the lines.
select core.create_entity_table('purchasing', 'purchase_order', false);

alter table purchasing.purchase_order
  add column supplier uuid,
  add column order_date date not null,
  add column required_by_date date,
  add column currency_code text not null default 'USD',
  add column status text not null default 'Draft'
    constraint ck_purchase_order_status
    check (status in ('Draft', 'To Receive', 'Completed', 'Cancelled')),
  add column subtotal numeric not null default 0,
  add column tax_total numeric not null default 0,
  add column grand_total numeric not null default 0,
  add column approval_cents integer not null default 0;

create index if not exists ix_purchase_order_supplier
  on purchasing.purchase_order (tenant_id, supplier);

-- Purchase Order lines: a child table (`is_child`), written only
-- through the parent order's `lines` field. Quantities are strictly
-- positive; tax rates are 0-100 percent.
select core.create_entity_table('purchasing', 'purchase_order_line', true);

alter table purchasing.purchase_order_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_purchase_order_line_qty_positive check (qty > 0),
  add column rate numeric not null default 0,
  add column tax_rate numeric not null default 0
    constraint ck_purchase_order_line_tax_range
    check (tax_rate >= 0 and tax_rate <= 100),
  add column amount numeric not null default 0,
  add column received_qty numeric not null default 0;

create index if not exists ix_purchase_order_line_item
  on purchasing.purchase_order_line (tenant_id, item);

-- Purchase Receipt: the submittable receipt document. `stock_entry`
-- links the Receipt `inventory.StockEntry` the submit hook posts (null
-- until submitted).
select core.create_entity_table('purchasing', 'purchase_receipt', false);

alter table purchasing.purchase_receipt
  add column supplier uuid not null,
  add column purchase_order uuid not null,
  add column posting_date date not null,
  add column warehouse uuid not null,
  add column stock_entry uuid;

create index if not exists ix_purchase_receipt_order
  on purchasing.purchase_receipt (tenant_id, purchase_order);

-- Purchase Receipt lines: a child table (`is_child`), written only
-- through the parent receipt's `lines` field.
select core.create_entity_table('purchasing', 'purchase_receipt_line', true);

alter table purchasing.purchase_receipt_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_purchase_receipt_line_qty_positive check (qty > 0),
  add column purchase_order_line text not null,
  add column rate numeric not null default 0;

create index if not exists ix_purchase_receipt_line_item
  on purchasing.purchase_receipt_line (tenant_id, item);
