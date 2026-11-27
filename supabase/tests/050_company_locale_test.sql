-- pgTAP: Company locale fields (issue #64).
--
-- Country selects the country pack; language and currency are optional
-- explicit overrides. The database keeps ISO shapes and stays additive
-- for existing companies (both columns nullable). Ends with a rollback.
begin;
select plan(13);

select has_column('core', 'company', 'country', 'company country exists');
select has_column('core', 'company', 'language', 'company language exists');
select has_column('core', 'company', 'currency', 'company currency exists');
select col_is_null('core', 'company', 'language', 'existing companies need no language');
select col_is_null('core', 'company', 'currency', 'existing companies need no currency');

select ok(
  exists (
    select 1 from pg_constraint
    where conrelid = 'core.company'::regclass
      and conname = 'ck_company_currency_shape'
  ),
  'currency has an ISO-4217 shape check');
select ok(
  exists (
    select 1 from pg_constraint
    where conrelid = 'core.company'::regclass
      and conname = 'ck_company_language_shape'
  ),
  'language has a BCP-47-ish shape check');

select lives_ok(
  $$insert into core.company (id, tenant_id, name, company_name, country, language, currency)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1',
       '11111111-1111-1111-1111-111111111111', 'COMP-50', 'Acme', 'HU', 'hu', 'HUF')$$,
  'a valid HU company inserts');

select throws_ok(
  $$insert into core.company (id, tenant_id, name, company_name, currency)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c2',
       '11111111-1111-1111-1111-111111111111', 'COMP-50-L', 'Acme', 'huf')$$,
  '23514'::char(5),
  'new row for relation "company" violates check constraint "ck_company_currency_shape"',
  'lowercase currency is refused with the currency constraint message');
select throws_ok(
  $$insert into core.company (id, tenant_id, name, company_name, currency)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c3',
       '11111111-1111-1111-1111-111111111111', 'COMP-50-H', 'Acme', 'HUFX')$$,
  '23514'::char(5),
  'new row for relation "company" violates check constraint "ck_company_currency_shape"',
  'four-letter currency is refused with the currency constraint message');
select throws_ok(
  $$insert into core.company (id, tenant_id, name, company_name, language)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c4',
       '11111111-1111-1111-1111-111111111111', 'COMP-50-LANG', 'Acme', 'hu_HU')$$,
  '23514'::char(5),
  'new row for relation "company" violates check constraint "ck_company_language_shape"',
  'underscore language is refused with the language constraint message');
select throws_ok(
  $$insert into core.company (id, tenant_id, name, company_name, language)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c5',
       '11111111-1111-1111-1111-111111111111', 'COMP-50-EMPTY', 'Acme', '')$$,
  '23514'::char(5),
  'new row for relation "company" violates check constraint "ck_company_language_shape"',
  'an empty language is refused at the database (kernel normalizes blank to NULL)');

-- A second tenant sees only its own company under forced RLS.
insert into core.company (id, tenant_id, name, company_name, country)
  values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c6',
    '22222222-2222-2222-2222-222222222222', 'COMP-50-OTHER', 'Other', 'DE');
set local role erp_engine;
select set_config('app.tenant_id', '11111111-1111-1111-1111-111111111111', true);
do $$
begin
  if exists (
    select 1 from core.company
    where tenant_id = '22222222-2222-2222-2222-222222222222'
      and name like 'COMP-50%'
  ) then
    raise exception 'tenant isolation leaked the other tenant company row';
  end if;
  perform set_config('test.locale_isolated', '1', true);
end $$;
reset role;
select ok(
  current_setting('test.locale_isolated', true) = '1',
  'tenant isolation hides the other tenant company row');

select * from finish();
rollback;
