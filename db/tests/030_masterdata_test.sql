-- pgTAP: masterdata reference tables (issue #45, ARCHITECTURE.md §20, §22).
--
-- Proves the module migration created tenant-scoped tables with the
-- business columns, forced RLS, the tenant_isolation policy, no client
-- grants, the uniqueness and check constraints, and row-level isolation
-- between tenants. The dynamic 009 suite covers these tables too; this
-- file pins the module's own contracts.
begin;
select plan(58);

-- Tables
select has_table('masterdata', 'currency', 'masterdata.currency exists');
select has_table('masterdata', 'currency_rate', 'masterdata.currency_rate exists');
select has_table('masterdata', 'uom', 'masterdata.uom exists');
select has_table('masterdata', 'uom_conversion', 'masterdata.uom_conversion exists');
select has_table('masterdata', 'country', 'masterdata.country exists');

-- Currency columns
select has_column('masterdata', 'currency', 'code', 'currency has code');
select has_column('masterdata', 'currency', 'currency_name', 'currency has currency_name');
select has_column('masterdata', 'currency', 'symbol', 'currency has symbol');
select has_column('masterdata', 'currency', 'decimal_places', 'currency has decimal_places');
select has_column('masterdata', 'currency', 'rounding', 'currency has rounding');
select has_column('masterdata', 'currency', 'active', 'currency has active');

-- Currency rate columns
select has_column('masterdata', 'currency_rate', 'from_currency', 'rate has from_currency');
select has_column('masterdata', 'currency_rate', 'to_currency', 'rate has to_currency');
select has_column('masterdata', 'currency_rate', 'rate_date', 'rate has rate_date');
select has_column('masterdata', 'currency_rate', 'rate', 'rate has rate');
select has_column('masterdata', 'currency_rate', 'source', 'rate has source');

-- UOM columns
select has_column('masterdata', 'uom', 'uom_name', 'uom has uom_name');
select has_column('masterdata', 'uom', 'symbol', 'uom has symbol');
select has_column('masterdata', 'uom', 'category', 'uom has category');
select has_column('masterdata', 'uom', 'active', 'uom has active');

-- Conversion columns
select has_column('masterdata', 'uom_conversion', 'from_uom', 'conversion has from_uom');
select has_column('masterdata', 'uom_conversion', 'to_uom', 'conversion has to_uom');
select has_column('masterdata', 'uom_conversion', 'factor', 'conversion has factor');

-- Country columns
select has_column('masterdata', 'country', 'alpha2', 'country has alpha2');
select has_column('masterdata', 'country', 'alpha3', 'country has alpha3');
select has_column('masterdata', 'country', 'country_name', 'country has country_name');
select has_column('masterdata', 'country', 'numeric_code', 'country has numeric_code');
select has_column('masterdata', 'country', 'calling_code', 'country has calling_code');
select has_column('masterdata', 'country', 'currency', 'country has currency');
select has_column('masterdata', 'country', 'active', 'country has active');

-- RLS is enabled and forced on every masterdata table (forced: the table
-- owner is not exempt either).
select is(
  (select count(*)::int from pg_class c
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'masterdata' and c.relkind = 'r'
      and not (c.relrowsecurity and c.relforcerowsecurity)),
  0, 'RLS is enabled and forced on every masterdata table');

-- Policies and grants
select policies_are('masterdata', 'currency', array['tenant_isolation'], 'currency has tenant_isolation policy');
select policies_are('masterdata', 'currency_rate', array['tenant_isolation'], 'rate has tenant_isolation policy');
select policies_are('masterdata', 'uom', array['tenant_isolation'], 'uom has tenant_isolation policy');
select policies_are('masterdata', 'uom_conversion', array['tenant_isolation'], 'conversion has tenant_isolation policy');
select policies_are('masterdata', 'country', array['tenant_isolation'], 'country has tenant_isolation policy');
select ok(not has_table_privilege('public', 'masterdata.currency',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on currency');
select ok(not has_table_privilege('public', 'masterdata.currency_rate',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on rates');
select ok(not has_table_privilege('public', 'masterdata.uom',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on uom');
select ok(not has_table_privilege('public', 'masterdata.uom_conversion',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on conversions');
select ok(not has_table_privilege('public', 'masterdata.country',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on country');
select ok(not has_table_privilege('public', 'masterdata.currency',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on currency');
select ok(not has_table_privilege('public', 'masterdata.currency_rate',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on rates');
select ok(not has_table_privilege('public', 'masterdata.uom',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on uom');
select ok(not has_table_privilege('public', 'masterdata.uom_conversion',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on conversions');
select ok(not has_table_privilege('public', 'masterdata.country',
  'select, insert, update, delete, truncate, references, trigger'),
  'public has no privileges on country');

-- Uniqueness indexes
select has_index('masterdata', 'currency', 'uq_currency_tenant_id_code', 'currency code unique per tenant');
select has_index('masterdata', 'currency_rate', 'uq_currency_rate_pair_day', 'rate unique per pair and day');
select has_index('masterdata', 'uom', 'uq_uom_tenant_id_symbol', 'uom symbol unique per tenant');
select has_index('masterdata', 'uom_conversion', 'uq_uom_conversion_pair', 'conversion unique per pair');
select has_index('masterdata', 'country', 'uq_country_tenant_id_alpha2', 'country alpha2 unique per tenant');
select has_index('masterdata', 'country', 'uq_country_tenant_id_alpha3', 'country alpha3 unique per tenant');

-- Constraint behaviour (statement level: no engine role needed)
select throws_ok(
  $$insert into masterdata.currency (tenant_id, name, code, currency_name)
     values ('00000000-0000-0000-0000-00000000000a', 'X-1', 'US1', 'Bad')$$,
  '23514'::char(5), null::text, 'lowercase/short codes are rejected');
select throws_ok(
  $$insert into masterdata.currency (tenant_id, name, code, currency_name, decimal_places)
     values ('00000000-0000-0000-0000-00000000000a', 'X-2', 'XXX', 'Bad', 9)$$,
  '23514'::char(5), null::text, 'decimal_places outside 0..6 are rejected');

-- Tenant isolation as the engine role (rolled back with the test)
grant usage on schema extensions to erp_engine; -- pgTAP functions; rolled back with the test
set local role erp_engine;
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000a', true);
insert into masterdata.currency (tenant_id, name, code, currency_name)
  values ('00000000-0000-0000-0000-00000000000a', 'T-1', 'TST', 'Test');
select throws_ok(
  $$insert into masterdata.currency (tenant_id, name, code, currency_name)
     values ('00000000-0000-0000-0000-00000000000a', 'T-2', 'TST', 'Dupe')$$,
  '23505'::char(5), null::text, 'duplicate currency codes are rejected');
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000b', true);
select is((select count(*)::int from masterdata.currency)::int, 0, 'another tenant sees no currencies');
select set_config('app.tenant_id', '00000000-0000-0000-0000-00000000000a', true);
select throws_ok(
  $$insert into masterdata.currency_rate (tenant_id, name, from_currency, to_currency, rate_date, rate)
     values ('00000000-0000-0000-0000-00000000000a', 'R-0',
       '00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000a1',
       '2026-01-01', 1)$$,
  '23514'::char(5), null::text, 'identity rate pairs are rejected');
select throws_ok(
  $$insert into masterdata.currency_rate (tenant_id, name, from_currency, to_currency, rate_date, rate)
     values ('00000000-0000-0000-0000-00000000000a', 'R-0',
       '00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000a2',
       '2026-01-01', 0)$$,
  '23514'::char(5), null::text, 'non-positive rates are rejected');
reset role;

select * from finish();
rollback;
