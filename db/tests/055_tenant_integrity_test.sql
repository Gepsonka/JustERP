-- pgTAP: tenant integrity in the schema (migration 0070, issue #343).
--
-- Tenant isolation lives in the engine, but the database still refuses a
-- row that points at another tenant's row: composite (tenant_id, <ref>)
-- foreign keys for the kernel and module references and a unique
-- (tenant_id, id) index on every entity table, plus the child-row parent
-- lookup in the lifecycle trigger (011_child_tables_test.sql).
-- Everything is seeded as the table owner and rolled back.
begin;
select plan(7);

-- Composite foreign keys exist: (tenant_id, ref) -> parent (tenant_id, id).
select is(
  (select count(*)::int
     from (values
       ('core.user_role', 'fk_user_role_granted_via_profile_id'),
       ('core.invitation', 'fk_invitation_role_profile_id'),
       ('core.invitation', 'fk_invitation_module_profile_id'),
       ('core.tenant_asset', 'fk_tenant_asset_company_id'),
       ('compliance.anonymization_log', 'fk_anonymization_log_run_id'),
       ('notifications.notification_email', 'fk_notification_email_notification_id'),
       ('printing.print_job', 'fk_print_job_format_id'),
       ('printing.print_format_version', 'fk_print_format_version_format_id'),
       ('reporting.report_run', 'fk_report_run_report_id'),
       ('webhooks.webhook_secret', 'fk_webhook_secret_subscription_id')) v(tbl, con)
     join pg_constraint c on c.conrelid = v.tbl::regclass and c.conname = v.con
    where c.contype = 'f'
      and pg_get_constraintdef(c.oid) like 'FOREIGN KEY (tenant_id, %'),
  10, 'the kernel and module references are composite (tenant_id, ref) foreign keys');

-- Every entity table (docstatus + tenant_id) carries a unique (tenant_id, id)
-- index; checked on the kernel and the installed modules' schemas.
select is_empty(
  $$select 1 from pg_class c
     join pg_namespace n on n.oid = c.relnamespace
    where c.relkind = 'r' and n.nspname not like 'pg\\_%' and n.nspname not in ('information_schema', 'extensions')
      and exists (select 1 from pg_attribute a
                   where a.attrelid = c.oid and a.attname = 'tenant_id' and not a.attisdropped)
      and exists (select 1 from pg_attribute a
                   where a.attrelid = c.oid and a.attname = 'docstatus' and not a.attisdropped)
      and not exists (select 1 from pg_index i
                       where i.indrelid = c.oid and i.indisunique
                         and i.indnatts = 2
                         and (select string_agg(a.attname, ',' order by k.ord)
                                from unnest(i.indkey) with ordinality k(attnum, ord)
                                join pg_attribute a on a.attrelid = c.oid and a.attnum = k.attnum)
                             = 'tenant_id,id')$$,
  'every entity table has a unique (tenant_id, id) index');
select ok(
  (select i.indisunique from pg_index i where i.indexrelid = 'core.ix_company_tenant_id_id'::regclass),
  'ix_company_tenant_id_id is UNIQUE');
select ok(
  (select i.indisunique from pg_index i where i.indexrelid = 'crm.ix_customer_tenant_id_id'::regclass),
  'ix_customer_tenant_id_id is UNIQUE');

-- Seed two tenants and a company each.
insert into core.tenant (id, name, slug) values
  ('55555555-aaaa-4000-8000-000000000001', 'T55 A', 't55a'),
  ('55555555-bbbb-4000-8000-000000000002', 'T55 B', 't55b');
insert into core.company (id, tenant_id, name) values
  ('c5c5c5c5-aaaa-4000-8000-000000000001', '55555555-aaaa-4000-8000-000000000001', 'COMP-55-A'),
  ('c5c5c5c5-bbbb-4000-8000-000000000002', '55555555-bbbb-4000-8000-000000000002', 'COMP-55-B');

-- Composite FK: an asset cannot name another tenant's company.
select throws_ok(
  $$insert into core.tenant_asset (tenant_id, company_id, kind, media_type, data, byte_size, sha256)
    values ('55555555-aaaa-4000-8000-000000000001', 'c5c5c5c5-bbbb-4000-8000-000000000002',
            'logo', 'image/png', '\x89504e47'::bytea, 4,
            '0019dfc4b7f26e36c3a57836d28516b1849d1a84c54d7d2053ea8f2d0526a7fe')$$,
  '23503'::char(5), null::text, 'a brand asset cannot point at another tenant''s company');
select lives_ok(
  $$insert into core.tenant_asset (tenant_id, company_id, kind, media_type, data, byte_size, sha256)
    values ('55555555-aaaa-4000-8000-000000000001', 'c5c5c5c5-aaaa-4000-8000-000000000001',
            'logo', 'image/png', '\x89504e47'::bytea, 4,
            '0019dfc4b7f26e36c3a57836d28516b1849d1a84c54d7d2053ea8f2d0526a7fe')$$,
  'a brand asset can point at its own tenant''s company');

-- Composite FK: an invitation cannot name another tenant's role profile.
insert into core.role_profile (id, tenant_id, name) values
  ('f5f5f5f5-bbbb-4000-8000-000000000002', '55555555-bbbb-4000-8000-000000000002', 'PROFILE-55-B');
select throws_ok(
  $$insert into core.invitation (tenant_id, email, role_profile_id)
    values ('55555555-aaaa-4000-8000-000000000001', 'x55@example.com',
            'f5f5f5f5-bbbb-4000-8000-000000000002')$$,
  '23503'::char(5), null::text, 'an invitation cannot name another tenant''s role profile');

select * from finish();
rollback;
