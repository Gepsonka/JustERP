-- Child tables (ARCHITECTURE.md §6.2, §11; issue #24). Forward-only.
--
-- Parent documents own the lifecycle: child rows change only while their
-- parent is a draft. That rule is a kernel write hook in Python now
-- (`erp_core.kernel.document_guards`, issue #358); this migration keeps
-- the child columns and index `core.apply_entity_standards` adds.
set lock_timeout = '5s';

-- Entity standards (the 0012 definition).
create or replace function core.apply_entity_standards(p_schema text, p_table text, p_is_child boolean default false)
returns void language plpgsql as $$
begin
  execute format('alter table %I.%I add column if not exists deleted_at timestamptz', p_schema, p_table);

  if p_is_child then
    execute format(
      'alter table %I.%I
         add column if not exists parent_id uuid not null,
         add column if not exists parent_field text not null,
         add column if not exists idx integer not null default 0',
      p_schema, p_table);
    execute format('create index if not exists %I on %I.%I (parent_id, parent_field, idx)',
      'ix_' || p_table || '_parent', p_schema, p_table);
  end if;

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);
end $$;

-- Re-apply the standards to child tables registered before this migration.
do $$
declare
  r record;
begin
  for r in select table_name from meta.entity where is_child and is_active loop
    perform core.apply_entity_standards(
      split_part(r.table_name, '.', 1), split_part(r.table_name, '.', 2), true);
  end loop;
end $$;
