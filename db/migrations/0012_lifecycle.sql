-- Document lifecycle: submit/cancel/amend with database-enforced immutability
-- (ARCHITECTURE.md §11, §19, issue #23). Forward-only.
--
-- * `meta.field.allow_on_submit` flags the fields that stay editable after
--   submit (§11); the API syncs it from `allow_on_submit: true` in YAML.
-- * The immutability rules themselves (submitted documents accept only
--   docstatus transitions, bookkeeping and `allow_on_submit` fields;
--   cancelled ones are frozen; deletes are draft-only) are kernel write
--   hooks in Python (`erp_core.kernel.document_guards`, issue #358).
set lock_timeout = '5s';

-- Field flag the lifecycle rules and the API read (§11).
alter table meta.field
  add column if not exists allow_on_submit boolean not null default false;

-- Entity standards: soft-delete stamp, child linkage, engine grants, audit.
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

-- Re-apply the standards to tables created before this migration.
-- Guarded: platform migrations apply before module tables exist.
do $$
begin
  if to_regclass('core.company') is not null then
    perform core.apply_entity_standards('core', 'company', false);
  end if;
  if to_regclass('crm.customer') is not null then
    perform core.apply_entity_standards('crm', 'customer', false);
  end if;
end $$;
