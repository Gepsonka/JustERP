-- pgTAP: the 0067 "no explicit choice" back-fill (issue #64).
--
-- The migration keeps an explicit `simple` that was saved after the lazy
-- row was created, but cannot distinguish an explicit first save of
-- `simple` from the untouched row. That limitation is asserted here and
-- documented in the migration/upgrade notes.
begin;
select plan(6);

set local session_replication_role = replica;

insert into core.tax_settings (id, tenant_id, name, provider, created_at, modified_at)
values
  ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d1',
   '11111111-1111-1111-1111-111111111111', 'TAXSET-AUTO', 'simple',
   '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
  ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d2',
   '22222222-2222-2222-2222-222222222222', 'TAXSET-OTHER', 'simple',
   '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
  ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d3',
   '33333333-3333-3333-3333-333333333333', 'TAXSET-EDITED', 'simple',
   '2026-01-01T00:00:00Z', '2026-02-01T00:00:00Z'),
  ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d4',
   '44444444-4444-4444-4444-444444444444', 'TAXSET-EXPLICIT-FIRST', 'simple',
   '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');

update core.tax_settings
  set provider = ''
  where provider = 'simple'
    and created_at = modified_at;

select ok(
  (select provider from core.tax_settings
    where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d1') = '',
  'an untouched auto-created simple row is cleared');
select ok(
  (select provider from core.tax_settings
    where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d2') = '',
  'the back-fill is not scoped to one tenant');
select ok(
  (select provider from core.tax_settings
    where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d3') = 'simple',
  'an explicitly edited simple row survives');
select ok(
  (select provider from core.tax_settings
    where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d4') = '',
  'limitation: an explicit first simple save is indistinguishable from auto');
select is(
  (select count(*) from core.tax_settings
    where id in ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d1',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d2',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d3',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d4')),
  4::bigint,
  'the other-tenant and explicit rows were not deleted');
select ok(
  (select count(*) from core.tax_settings
    where id in ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d1',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d2',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d3',
                 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0d4')) = 4,
  'the back-fill only changes the provider column');

select * from finish();
rollback;
