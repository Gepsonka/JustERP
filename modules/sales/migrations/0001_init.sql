-- Sales module storage (issue #48, ARCHITECTURE.md §6, §10.4, §10.7).
--
-- Strict absence: everything the optional `sales` module needs lives
-- here in its own migration under schema `sales` — never in the
-- platform migrations. Quotation, Sales Order and Delivery Note (+
-- their child line tables) are ordinary metadata-driven entities;
-- Item Price backs the default `sales.pricing` service. Links to
-- `crm.Customer`, `inventory.Item`, `inventory.Warehouse` and
-- `inventory.StockEntry` need no foreign keys: cross-module links are
-- validated by the engine write path (tenant-scoped reads), so enabling
-- or disabling a neighbour can never break this schema.
--
-- Forward-only: created through `core.create_entity_table` so standard
-- columns, indexes, RLS, grants and the audit trigger stay consistent.
-- Totals (`subtotal`, `discount_total`, `tax_total`, `grand_total`) and
-- line `amount` stay nullable with no defaults: the metadata marks them
-- `read_only`, so the write model rejects client-supplied values and the
-- module fills them from the lines after every create and update.

create schema if not exists sales;

-- Quotation: the opening offer. `customer` stays nullable at the
-- storage layer so the header-only demo row loads through the raw demo
-- loader (which cannot express link UUIDs); the API requires it on
-- every write. `status` moves Draft -> Sent -> Accepted (or Expired /
-- Lost) through ordinary writes; an Accepted quotation converts to a
-- Sales Order through the module's make-order route.
select core.create_entity_table('sales', 'quotation', false);

alter table sales.quotation
  add column customer uuid,
  add column valid_until date not null,
  add column currency_code text not null default 'USD',
  add column status text not null default 'Draft'
    constraint ck_quotation_status
    check (status in ('Draft', 'Sent', 'Accepted', 'Expired', 'Lost')),
  add column subtotal numeric,
  add column discount_total numeric,
  add column tax_total numeric,
  add column grand_total numeric,
  add column notes text;

-- Quotation lines: a child table (`is_child`), written only through the
-- parent's `lines` field. `rate` is nullable on write (the pricing
-- service fills it); `amount` is always recomputed server-side.
-- Quantities are strictly positive.
select core.create_entity_table('sales', 'quotation_line', true);

alter table sales.quotation_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_quotation_line_qty_positive check (qty > 0),
  add column rate numeric,
  add column discount_percent numeric not null default 0
    constraint ck_quotation_line_discount_range
    check (discount_percent >= 0 and discount_percent <= 100),
  add column tax_rate numeric not null default 0
    constraint ck_quotation_line_tax_range
    check (tax_rate >= 0 and tax_rate <= 100),
  add column amount numeric;

create index if not exists ix_quotation_line_item
  on sales.quotation_line (tenant_id, item);

-- Sales Order: the confirmed demand. `status` is server-managed
-- (Draft -> To Deliver on submit -> Completed when fully delivered;
-- Cancelled on cancel) and `source_quotation` links the Accepted
-- quotation the order was made from. `delivery_date` is the one field
-- that may still change after submit (`allow_on_submit`).
select core.create_entity_table('sales', 'sales_order', false);

alter table sales.sales_order
  add column customer uuid not null,
  add column source_quotation uuid,
  add column order_date date not null,
  add column delivery_date date,
  add column currency_code text not null default 'USD',
  add column status text not null default 'Draft'
    constraint ck_sales_order_status
    check (status in ('Draft', 'To Deliver', 'Completed', 'Cancelled')),
  add column subtotal numeric,
  add column discount_total numeric,
  add column tax_total numeric,
  add column grand_total numeric,
  add column notes text;

create index if not exists ix_sales_order_source_quotation
  on sales.sales_order (tenant_id, source_quotation)
  where source_quotation is not null and deleted_at is null;

select core.create_entity_table('sales', 'sales_order_line', true);

alter table sales.sales_order_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_sales_order_line_qty_positive check (qty > 0),
  add column rate numeric,
  add column discount_percent numeric not null default 0
    constraint ck_sales_order_line_discount_range
    check (discount_percent >= 0 and discount_percent <= 100),
  add column tax_rate numeric not null default 0
    constraint ck_sales_order_line_tax_range
    check (tax_rate >= 0 and tax_rate <= 100),
  add column amount numeric;

create index if not exists ix_sales_order_line_item
  on sales.sales_order_line (tenant_id, item);

-- Delivery Note: the shipment against a submitted order. Submitting
-- creates and submits an `inventory.StockEntry` of type Issue (linked
-- back through `stock_entry`); cancelling the note cancels that entry.
-- `sales_order_line` on each line names the order line it delivers, so
-- partial deliveries and the over-delivery guard can track quantities
-- per order line.
select core.create_entity_table('sales', 'delivery_note', false);

alter table sales.delivery_note
  add column customer uuid not null,
  add column sales_order uuid not null,
  add column posting_date date not null,
  add column warehouse uuid not null,
  add column stock_entry uuid,
  add column currency_code text not null default 'USD',
  add column subtotal numeric,
  add column discount_total numeric,
  add column tax_total numeric,
  add column grand_total numeric,
  add column notes text;

create index if not exists ix_delivery_note_sales_order
  on sales.delivery_note (tenant_id, sales_order)
  where deleted_at is null;

select core.create_entity_table('sales', 'delivery_note_line', true);

alter table sales.delivery_note_line
  add column item uuid not null,
  add column qty numeric not null
    constraint ck_delivery_note_line_qty_positive check (qty > 0),
  add column rate numeric,
  add column sales_order_line uuid,
  add column discount_percent numeric not null default 0
    constraint ck_delivery_note_line_discount_range
    check (discount_percent >= 0 and discount_percent <= 100),
  add column tax_rate numeric not null default 0
    constraint ck_delivery_note_line_tax_range
    check (tax_rate >= 0 and tax_rate <= 100),
  add column amount numeric;

create index if not exists ix_delivery_note_line_item
  on sales.delivery_note_line (tenant_id, item);

create index if not exists ix_delivery_note_line_order_line
  on sales.delivery_note_line (tenant_id, sales_order_line)
  where sales_order_line is not null and deleted_at is null;

-- Item Price: the default selling rate of one item in one currency.
-- The pricing service picks the latest `valid_from` on or before the
-- pricing date whose range still covers it; open ends (`valid_from` /
-- `valid_until` null) mean since forever / no end.
select core.create_entity_table('sales', 'item_price', false);

alter table sales.item_price
  add column item uuid not null,
  add column currency_code text not null default 'USD',
  add column price numeric not null
    constraint ck_item_price_positive check (price > 0),
  add column valid_from date,
  add column valid_until date
    constraint ck_item_price_range
    check (valid_until is null or valid_from is null or valid_until >= valid_from);

create index if not exists ix_item_price_lookup
  on sales.item_price (tenant_id, item, currency_code, valid_from);
