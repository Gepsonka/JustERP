-- pgTAP: what every entity table has (§6.2), read from the catalogue of the
-- installed modules and the kernel, and the outbox shape (§13.1). The tables
-- are generated (ADR 0013): `erp db check` compares them with the metadata.
begin;
select plan(13);

create temporary view entity_table as
  select e.key, e.table_name::regclass as oid, e.is_child, e.is_singleton
    from meta.entity e
   where e.is_active and to_regclass(e.table_name) is not null;
select ok((select count(*) from entity_table where is_child) > 5
      and (select count(*) from entity_table where is_singleton) > 1
      and (select count(*) from entity_table where not is_child) > 30,
  'there are entity, child and singleton tables to check');

select is_empty(
  $$select t.key, c.name
      from entity_table t
     cross join (values
       ('id', true), ('tenant_id', true), ('docstatus', true), ('workflow_state', false),
       ('owner_id', false), ('created_at', true), ('created_by', false), ('modified_at', true),
       ('modified_by', false), ('version', true), ('custom', true), ('deleted_at', false)
     ) c(name, required)
      left join pg_attribute a on a.attrelid = t.oid and a.attname = c.name
     where a.attnotnull is distinct from c.required$$,
  'every entity table has the standard columns');
select is_empty(
  $$select t.key, c.name
      from entity_table t
     cross join (values ('parent_id'), ('parent_field'), ('idx')) c(name)
      left join pg_attribute a on a.attrelid = t.oid and a.attname = c.name
     where t.is_child and a.attnotnull is distinct from true$$,
  'every child table has the link to its parent');
select is_empty(
  $$select t.key from entity_table t
      join pg_attribute a on a.attrelid = t.oid and a.attname = 'name'
     where a.attnotnull = t.is_child$$,
  'a document has a name, a child row may have one');
select is_empty(
  $$select t.key from entity_table t
     where not t.is_child
       and not exists (select 1 from pg_constraint k
                        where k.conrelid = t.oid and k.contype = 'u'
                          and pg_get_constraintdef(k.oid) = 'UNIQUE (tenant_id, name)')$$,
  'names are unique per tenant');
select is_empty(
  $$select t.key from entity_table t
     where t.is_singleton
       and not exists (select 1 from pg_index i
                        where i.indrelid = t.oid and i.indisunique and i.indpred is null
                          and pg_get_indexdef(i.indexrelid) like '%(tenant_id)')$$,
  'a singleton table takes one row per tenant');

-- One document per tenant, and concurrent first reads create it once.
insert into core.tax_settings (tenant_id, name)
  values ('00000000-0000-0000-0000-000000000101', 'S1');
select throws_ok(
  $$insert into core.tax_settings (tenant_id, name)
    values ('00000000-0000-0000-0000-000000000101', 'S2')$$,
  '23505'::char(5), null::text, 'a second row of the same tenant is refused');
select is_empty(
  $$insert into core.tax_settings (tenant_id, name)
    values ('00000000-0000-0000-0000-000000000101', 'S3')
    on conflict (tenant_id) do nothing returning id$$,
  'ON CONFLICT DO NOTHING keeps concurrent first reads idempotent');
select lives_ok(
  $$insert into core.tax_settings (tenant_id, name)
    values ('00000000-0000-0000-0000-000000000102', 'S1')$$,
  'another tenant has its own row');

-- Grants
select is_empty(
  $$select table_schema, table_name from information_schema.role_table_grants
     where grantee = 'PUBLIC' and table_schema in ('core', 'meta', 'events', 'queue', 'audit')$$,
  'PUBLIC has no rights on the kernel tables');

-- Postgres is plain storage (epic #364): what is left goes with issue #363.
select is(
  (select array_agg(p.oid::regprocedure::text)
     from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname in ('core', 'meta', 'events', 'queue', 'audit')),
  array['core.uuid_v7()'], 'uuid_v7 is the only function of the kernel');
select is(substr(core.uuid_v7()::text, 15, 1), '7', 'uuid_v7 sets version 7');

-- Outbox
select columns_are('events', 'outbox',
  array['id', 'tenant_id', 'event_type', 'entity_key', 'document_id', 'payload', 'records', 'emptied_at',
        'created_at', 'dispatched_at'],
  'outbox matches §13.1');

select * from finish();
rollback;
