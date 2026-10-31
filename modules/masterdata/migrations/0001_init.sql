-- Master data reference tables (issue #45, ARCHITECTURE.md §20).
-- Currency and exchange rates, units of measure with conversions, and
-- countries. Forward-only: created through core.create_entity_table so
-- standard columns, indexes, RLS, grants and the audit trigger stay
-- consistent.
create schema if not exists masterdata;

-- ISO 4217 currencies: the code is the business key (unique per tenant),
-- decimal_places and rounding drive round_currency in erp_masterdata.
select core.create_entity_table('masterdata', 'currency', false);

alter table masterdata.currency
  add column code text not null,
  add column currency_name text not null,
  add column symbol text,
  add column decimal_places integer not null default 2
    constraint ck_currency_decimal_places check (decimal_places between 0 and 6),
  add column rounding text not null default 'half_up'
    constraint ck_currency_rounding check (rounding in ('half_up', 'half_even', 'up', 'down')),
  add column active boolean not null default true;

alter table masterdata.currency
  add constraint ck_currency_code_format check (code ~ '^[A-Z]{3}$');

-- Soft-deleted codes stay out so re-adding a removed code never conflicts.
create unique index if not exists uq_currency_tenant_id_code
  on masterdata.currency (tenant_id, code)
  where deleted_at is null;

-- Append-only exchange-rate history: one quote per pair and day. Quotes
-- say how many to_currency units one from_currency unit buys; the rate
-- lookup falls back to the inverse pair, so tenants only store the
-- direction they receive.
select core.create_entity_table('masterdata', 'currency_rate', false);

alter table masterdata.currency_rate
  add column from_currency uuid not null,
  add column to_currency uuid not null,
  add column rate_date date not null,
  add column rate numeric not null
    constraint ck_currency_rate_positive check (rate > 0),
  add column source text;

alter table masterdata.currency_rate
  add constraint ck_currency_rate_pair check (from_currency <> to_currency);

create unique index if not exists uq_currency_rate_pair_day
  on masterdata.currency_rate (tenant_id, from_currency, to_currency, rate_date)
  where deleted_at is null;

create index if not exists ix_currency_rate_lookup
  on masterdata.currency_rate (tenant_id, from_currency, to_currency, rate_date desc);

-- Units of measure: the symbol is the business key (unique per tenant)
-- and conversions resolve through it. Category gates conversions: a
-- conversion only ever connects two units of the same category.
select core.create_entity_table('masterdata', 'uom', false);

alter table masterdata.uom
  add column uom_name text not null,
  add column symbol text not null,
  add column category text not null
    constraint ck_uom_category check (category in ('Count', 'Mass', 'Volume', 'Length', 'Time')),
  add column active boolean not null default true;

create unique index if not exists uq_uom_tenant_id_symbol
  on masterdata.uom (tenant_id, symbol)
  where deleted_at is null;

-- Conversion factors: factor multiplies a from_uom quantity into to_uom.
-- One direction is stored; the service derives the inverse and chains
-- within a category.
select core.create_entity_table('masterdata', 'uom_conversion', false);

alter table masterdata.uom_conversion
  add column from_uom uuid not null,
  add column to_uom uuid not null,
  add column factor numeric not null
    constraint ck_uom_conversion_positive check (factor > 0);

alter table masterdata.uom_conversion
  add constraint ck_uom_conversion_pair check (from_uom <> to_uom);

create unique index if not exists uq_uom_conversion_pair
  on masterdata.uom_conversion (tenant_id, from_uom, to_uom)
  where deleted_at is null;

-- ISO 3166-1 countries with an optional default currency link.
select core.create_entity_table('masterdata', 'country', false);

alter table masterdata.country
  add column alpha2 text not null,
  add column alpha3 text not null,
  add column country_name text not null,
  add column numeric_code text,
  add column calling_code text,
  add column currency uuid,
  add column active boolean not null default true;

alter table masterdata.country
  add constraint ck_country_alpha2_format check (alpha2 ~ '^[A-Z]{2}$'),
  add constraint ck_country_alpha3_format check (alpha3 ~ '^[A-Z]{3}$'),
  add constraint ck_country_numeric_format check (numeric_code is null or numeric_code ~ '^[0-9]{3}$');

create unique index if not exists uq_country_tenant_id_alpha2
  on masterdata.country (tenant_id, alpha2)
  where deleted_at is null;

create unique index if not exists uq_country_tenant_id_alpha3
  on masterdata.country (tenant_id, alpha3)
  where deleted_at is null;
