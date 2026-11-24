-- Hungary tax pack storage (issue #63, ARCHITECTURE.md §20).
--
-- Strict absence: rates, categories and pack settings live in the optional
-- module's own schema, never in a platform migration. Rates are data with
-- valid-from/valid-to dates, so a rate change adds a row instead of
-- rewriting what a past document calculated. The kernel engine and the
-- invoicing module never import this package; the pack registers itself
-- through the `tax.provider.hu` service/feature seam.
--
-- Forward-only: created through `core.create_entity_table` so the standard
-- columns, RLS, grants and audit trigger stay consistent.
set lock_timeout = '5s';

create schema if not exists tax_hu;

-- Finiteness predicate for rate amounts (NaN defeats comparisons).
create or replace function tax_hu.is_finite_amount(value numeric)
returns boolean language sql immutable as $$
  select value <> 'NaN'::numeric
    and value < 'Infinity'::numeric
    and value > '-Infinity'::numeric
$$;

revoke all on function tax_hu.is_finite_amount(numeric)
  from public, anon, authenticated;
grant execute on function tax_hu.is_finite_amount(numeric) to erp_engine;

-- Tax category: the statutory treatment and the exemption reason shown on
-- documents. Codes are stable data (standard, reduced18, exempt, ...).
select core.create_entity_table('tax_hu', 'tax_category', false);

alter table tax_hu.tax_category
  add column code text not null,
  add column treatment text not null default 'vat'
    constraint ck_tax_hu_category_treatment
    check (treatment in ('vat', 'exempt', 'reverse_charge', 'intra_eu', 'export')),
  add column exemption_reason text,
  add column active boolean not null default true,
  add column is_system boolean not null default false;

create unique index if not exists ux_tax_hu_category_code
  on tax_hu.tax_category (tenant_id, lower(code));

-- Tax rate: one validity range per code. A rate change closes the old row
-- (valid_to) and inserts the next one; documents dated in the old range
-- keep using the old rate forever.
select core.create_entity_table('tax_hu', 'tax_rate', false);

alter table tax_hu.tax_rate
  add column code text not null,
  add column category uuid not null,
  add column rate numeric not null default 0
    constraint ck_tax_hu_rate_value check (
      tax_hu.is_finite_amount(rate) and rate >= 0 and rate <= 100),
  add column valid_from date not null,
  add column valid_to date
    constraint ck_tax_hu_rate_validity check (valid_to is null or valid_to >= valid_from),
  add column active boolean not null default true,
  add column is_system boolean not null default false;

create unique index if not exists ux_tax_hu_rate_code_from
  on tax_hu.tax_rate (tenant_id, code, valid_from);
create index if not exists ix_tax_hu_rate_lookup
  on tax_hu.tax_rate (tenant_id, category, valid_from desc)
  where active and deleted_at is null;

-- Tax settings: the pack's singleton. Accounts are optional; with no
-- accounting module the values stay empty and pricing still works. The
-- kernel-level active provider lives in core.TaxSettings.
select core.create_entity_table('tax_hu', 'tax_settings', false);

alter table tax_hu.tax_settings
  add column default_category text not null default 'standard',
  add column allow_line_override boolean not null default true,
  add column output_tax_account uuid,
  add column input_tax_account uuid;

select core.make_singleton('tax_hu', 'tax_settings');
