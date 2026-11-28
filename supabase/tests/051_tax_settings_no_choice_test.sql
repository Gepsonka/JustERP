-- pgTAP: Tax Settings stores "no explicit provider choice" (issue #64).
begin;
select plan(3);

select has_column('core', 'tax_settings', 'provider', 'tax settings provider column exists');
select ok(
  (select pg_get_expr(d.adbin, d.adrelid) from pg_attrdef d
    join pg_attribute a on a.attrelid = d.adrelid and a.attnum = d.adnum
    join pg_class c on c.oid = d.adrelid
    join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'core' and c.relname = 'tax_settings' and a.attname = 'provider')
    = (quote_literal('') || '::text'),
  'the provider column default is empty, not simple');

insert into core.tax_settings (id, tenant_id, name)
  values ('c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c7',
    '11111111-1111-1111-1111-111111111111', 'TAXSET-51');
select ok(
  (select provider from core.tax_settings
    where id = 'c0c0c0c0-c0c0-c0c0-c0c0-c0c0c0c0c0c7') = '',
  'an auto-created row stores no explicit provider');

select * from finish();
rollback;
