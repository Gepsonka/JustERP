-- pgTAP: migration 0049 tenant language defaults and string overrides (issue #254).
-- Columns, defaults, the allowed-list ceiling, the new customization kind,
-- and unchanged RLS/grants. Run with `supabase test db`.
begin;
select plan(15);

-- Tenant language columns exist with the right shape.
select has_column('core', 'tenant', 'default_language', 'tenant has default_language');
select has_column('core', 'tenant', 'allowed_languages', 'tenant has allowed_languages');
select col_is_null('core', 'tenant', 'default_language', 'default language is optional (0050)');
select is(
  (select column_default from information_schema.columns
    where table_schema = 'core' and table_name = 'tenant'
      and column_name = 'default_language'),
  null, 'default language has no column default');
select ok(
  (select pg_get_constraintdef(oid) like '%default_language = ANY (allowed_languages)%'
     from pg_constraint where conrelid = 'core.tenant'::regclass
       and conname = 'ck_tenant_default_language_allowed'),
  'default language must be inside the allowed list');

-- Defaults and the ceiling behave.
insert into core.tenant (id, name, slug) values
  ('d4d4d4d4-4444-4444-4444-444444444444', 'Lang A', 'lang-a');
select is(
  (select default_language from core.tenant where slug = 'lang-a'),
  null, 'new tenants carry no default (Accept-Language applies)');
select is(
  (select allowed_languages from core.tenant where slug = 'lang-a'),
  null, 'allowed_languages defaults to null (every supported language)');
update core.tenant set default_language = 'de', allowed_languages = array['de', 'fr']
  where slug = 'lang-a';
select is(
  (select default_language from core.tenant where slug = 'lang-a'),
  'de', 'default language round-trips');
select throws_ok(
  $$update core.tenant set default_language = 'ja' where slug = 'lang-a'$$,
  '23514', null,
  'default language outside the allowed list is rejected');
update core.tenant set allowed_languages = array['de'], default_language = null
  where slug = 'lang-a';
select is(
  (select count(*)::int from core.tenant
    where slug = 'lang-a' and default_language is null
      and allowed_languages = array['de']),
  1, 'an empty default passes the ceiling with a restricted list');

-- The string_override kind is accepted by the check constraint.
insert into meta.customization (tenant_id, target, kind, payload)
  select id, 'shell.nav.home', 'string_override',
         '{"language": "de", "value": "Start"}'
    from core.tenant where slug = 'lang-a';
select is(
  (select count(*)::int from meta.customization
    where target = 'shell.nav.home' and kind = 'string_override'),
  1, 'string_override rows are accepted');

-- RLS and grants are unchanged: tenant isolation still forced, engine-only.
select is(
  (select count(*)::int from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'meta' and c.relname = 'customization'
      and c.relrowsecurity and c.relforcerowsecurity),
  1, 'RLS is still enabled and forced on customization');
select policies_are('meta', 'customization', array['tenant_isolation'],
  'customization is still tenant-scoped');
select table_privs_are('meta', 'customization', 'erp_engine',
  array['DELETE', 'INSERT', 'SELECT', 'UPDATE'], 'engine still has full DML on customization');
select is_empty(
  $$select 1 from information_schema.role_table_grants
    where table_schema = 'meta' and table_name = 'customization'
      and grantee in ('anon', 'authenticated')$$,
  'anon and authenticated still have no grants on customization');

select * from finish();
rollback;
