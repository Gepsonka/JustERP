-- Kernel tax settings (issue #63, ARCHITECTURE.md §20).
--
-- The tax engine is a kernel service: its interface lives in
-- `erp_core.tax` and this singleton records the active provider code per
-- tenant. The kernel never names a country module; a country pack
-- registers `tax.provider.<code>` and the admin selects that code here.
-- An unset or `simple` value keeps the built-in percentage provider, so a
-- minimal database is fully working without any country pack.
--
-- Forward-only: created through `core.create_entity_table` so the standard
-- columns, RLS, grants and audit trigger stay consistent.
set lock_timeout = '5s';

select core.create_entity_table('core', 'tax_settings', false);

alter table core.tax_settings
  add column if not exists provider text not null default 'simple';

select core.apply_entity_standards('core', 'tax_settings', false);
select core.make_singleton('core', 'tax_settings');
