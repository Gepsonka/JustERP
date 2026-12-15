-- Company country, language and currency (issue #64).
--
-- The kernel Company entity is the tenant's official establishment: its
-- `country` selects a country pack's regional defaults, and the optional
-- `language`/`currency` override what the pack would suggest. Additive
-- only: existing companies keep NULL on the two new columns and read the
-- country pack or the tenant/base-currency fallback exactly as before.
set lock_timeout = '5s';

alter table core.company
  add column if not exists language text,
  add column if not exists currency text;

-- ISO shapes only; blank is treated as "no opinion" by the kernel
-- validator and normalized to NULL before it reaches these constraints.
alter table core.company
  drop constraint if exists ck_company_language_shape,
  add constraint ck_company_language_shape
    check (language is null or language ~ '^[A-Za-z]{2,3}(-[A-Za-z]{2,4})?$'),
  drop constraint if exists ck_company_currency_shape,
  add constraint ck_company_currency_shape
    check (currency is null or currency ~ '^[A-Z]{3}$');

-- Manual rollback:
-- alter table core.company drop constraint if exists ck_company_currency_shape;
-- alter table core.company drop constraint if exists ck_company_language_shape;
-- alter table core.company drop column if exists currency, drop column if exists language;
