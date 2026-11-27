-- pgTAP: Company locale fields (issue #64).
--
-- Country selects the country pack; language and currency are optional
-- explicit overrides. The database keeps ISO shapes and stays additive
-- for existing companies (both columns nullable). Ends with a rollback.
begin;
select plan(8);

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
select throws_ok(
  $$insert into core.company (id, tenant_id, name, company_name, currency)
     values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c1',
       '11111111-1111-1111-1111-111111111111', 'COMP-50', 'Acme', 'huf')$$,
  '23514'::char(5), null::text, 'lowercase currency is refused');

select * from finish();
rollback;
