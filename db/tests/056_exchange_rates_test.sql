-- pgTAP: exchange_rates module tables (issue #95, ARCHITECTURE.md §9.11, §22).
--
-- The keys that make repeated fetches harmless: one settings row per
-- company, one schedule entry per company and day, one origin per currency
-- pair and day. Real tables; the file ends with a rollback.
begin;
select plan(13);

select has_table('exchange_rates', 'rate_settings', 'settings table exists');
select has_table('exchange_rates', 'rate_fetch', 'fetch log table exists');
select has_table('exchange_rates', 'fetched_rate', 'origin table exists');

insert into core.tenant (id, name, slug)
values ('95959595-9595-9595-9595-959595959595', 'Rates', 'rates-95-pgtap');
insert into core.company (id, tenant_id, name, company_name)
values ('95950000-0000-0000-0000-000000000001', '95959595-9595-9595-9595-959595959595',
  'COMP-1', 'Rates');
insert into masterdata.currency (id, tenant_id, name, code, currency_name, decimal_places)
values
('95950000-0000-0000-0000-000000000002', '95959595-9595-9595-9595-959595959595',
  'CURR-EUR', 'EUR', 'Euro', 2),
('95950000-0000-0000-0000-000000000003', '95959595-9595-9595-9595-959595959595',
  'CURR-HUF', 'HUF', 'Forint', 2);
insert into masterdata.currency_rate
(id, tenant_id, name, from_currency, to_currency, rate_date, rate)
values ('95950000-0000-0000-0000-000000000004', '95959595-9595-9595-9595-959595959595', 'FX-1',
  '95950000-0000-0000-0000-000000000002', '95950000-0000-0000-0000-000000000003',
  '2026-12-23', 366.98);

prepare settings as
insert into exchange_rates.rate_settings (tenant_id, name, company)
values ('95959595-9595-9595-9595-959595959595', core.uuid_v7()::text,
  '95950000-0000-0000-0000-000000000001');
select lives_ok('settings', 'a company gets settings');
select throws_ok('settings', '23505', null, 'but only once');
select results_eq(
  $$select enabled, status, rate_type from exchange_rates.rate_settings
    where tenant_id = '95959595-9595-9595-9595-959595959595'$$,
  $$values (false, 'Off', 'Mid')$$,
  'settings start switched off');

prepare scheduled as
insert into exchange_rates.rate_fetch (tenant_id, name, company, started_by, expected_date)
values ('95959595-9595-9595-9595-959595959595', core.uuid_v7()::text,
  '95950000-0000-0000-0000-000000000001', 'Schedule', '2026-12-23');
prepare by_person as
insert into exchange_rates.rate_fetch (tenant_id, name, company, expected_date)
values ('95959595-9595-9595-9595-959595959595', core.uuid_v7()::text,
  '95950000-0000-0000-0000-000000000001', '2026-12-23');
select lives_ok('scheduled', 'the schedule logs a day');
select throws_ok('scheduled', '23505', null, 'in one entry');
select lives_ok('by_person', 'a person may fetch the same day');
select lives_ok('by_person', 'more than once');

prepare origin as
insert into exchange_rates.fetched_rate
(tenant_id, name, from_currency, to_currency, rate_date, rate, provider, rate_type, method,
  currency_rate, written_version)
values ('95959595-9595-9595-9595-959595959595', core.uuid_v7()::text,
  '95950000-0000-0000-0000-000000000002', '95950000-0000-0000-0000-000000000003',
  '2026-12-23', 366.98, 'MNB', 'Mid', 'Published', '95950000-0000-0000-0000-000000000004', 1);
select lives_ok('origin', 'a rate has an origin');
select throws_ok('origin', '23505', null, 'exactly one per pair and day');

delete from masterdata.currency_rate where id = '95950000-0000-0000-0000-000000000004';
select is_empty(
  $$select 1 from exchange_rates.fetched_rate
    where tenant_id = '95959595-9595-9595-9595-959595959595'$$,
  'the origin goes with its rate');

select * from finish();
rollback;
