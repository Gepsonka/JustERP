-- Child-table lifecycle backstop (ARCHITECTURE.md §6.2, §11; issue #24).
-- Forward-only.
--
-- Parent documents own the lifecycle: the API writes child rows only inside
-- the parent's transaction (draft parents) and rejects direct child writes,
-- but out-of-band engine SQL could still mutate the rows of a submitted or
-- cancelled document. `core.enforce_child_parent_lifecycle()` closes that
-- gap the same way `core.enforce_lifecycle_immutable()` does for parents:
-- child rows resolve their parent through the metadata catalog
-- (`meta.entity.definition` fields of type `table` targeting the child
-- entity whose `parent_field` matches), and writes are rejected unless the
-- parent is a draft (docstatus 0). Orphan rows (no visible parent row) are
-- rejected like a foreign-key violation. Tables with no catalog mapping
-- (scratch schemas, not-yet-synced modules) stay permissive, mirroring the
-- parent trigger.
--
-- `core.apply_entity_standards` attaches the trigger for child tables, so
-- tables created later through `core.create_entity_table(p_is_child => true)`
-- are guarded automatically.
set lock_timeout = '5s';

-- Child lifecycle guard. Runs as the caller (the engine): it reads the
-- global catalog, which is engine-only, so no SECURITY DEFINER is needed.
create or replace function core.enforce_child_parent_lifecycle()
returns trigger language plpgsql as $$
declare
  v_child_key text;
  v_parent_table text;
  v_parent_schema text;
  v_parent_name text;
  v_parent_id uuid;
  v_parent_field text;
  v_docstatus smallint;
begin
  if tg_op = 'DELETE' then
    v_parent_id := old.parent_id;
    v_parent_field := old.parent_field;
  else
    v_parent_id := new.parent_id;
    v_parent_field := new.parent_field;
  end if;

  select key into v_child_key from meta.entity
    where table_name = tg_table_schema || '.' || tg_table_name;
  if not found then
    -- Scratch table with no catalog entry: stay permissive.
    if tg_op = 'DELETE' then
      return old;
    end if;
    return new;
  end if;

  -- The parent entity is the one whose `table` field targets this child
  -- under this row's `parent_field` name (§7.3).
  select e.table_name into v_parent_table
    from meta.entity e,
         lateral jsonb_array_elements(coalesce(e.definition -> 'fields', '[]'::jsonb)) fld
    where coalesce(e.is_child, false) is not true
      and fld ->> 'name' = v_parent_field
      and fld ->> 'type' = 'table'
      and fld ->> 'target' = v_child_key
    limit 1;
  if not found then
    -- Catalog has the child but no parent field mapping yet (module
    -- mid-install): stay permissive rather than blocking the install.
    if tg_op = 'DELETE' then
      return old;
    end if;
    return new;
  end if;

  v_parent_schema := split_part(v_parent_table, '.', 1);
  v_parent_name := split_part(v_parent_table, '.', 2);
  execute format('select docstatus from %I.%I where id = $1',
    v_parent_schema, v_parent_name)
    into v_docstatus using v_parent_id;
  if not found then
    raise foreign_key_violation using
      message = format('Child row in %.%I has no parent %.%I row %.%L',
        tg_table_schema, tg_table_name, v_parent_schema, v_parent_name, v_parent_id),
      hint = 'Write child rows through the parent document so the parent is saved first';
  end if;
  if v_docstatus <> 0 then
    if tg_op = 'DELETE' then
      raise exception 'Cannot delete %.% child row: the parent document is not a draft',
        tg_table_schema, tg_table_name
        using errcode = 'P0001', hint = 'Amend the parent document instead of editing it',
              detail = format('parent docstatus=%s', v_docstatus);
    end if;
    raise exception 'Cannot write %.% child row: the parent document is not a draft',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Amend the parent document instead of editing it',
            detail = format('parent docstatus=%s', v_docstatus);
  end if;

  if tg_op = 'DELETE' then
    return old;
  end if;
  return new;
end $$;

-- Lifecycle guard for child tables alongside the existing parent wiring.
-- Replaces the 0012 definition; the parent branches are unchanged.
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

  execute format('alter table %I.%I enable row level security', p_schema, p_table);
  execute format('alter table %I.%I force row level security', p_schema, p_table);
  execute format('drop policy if exists tenant_isolation on %I.%I', p_schema, p_table);
  execute format(
    $p$create policy tenant_isolation on %I.%I
         using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
         with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)$p$,
    p_schema, p_table);

  -- Single data path (§6.4, §23): only the engine touches business tables.
  execute format('grant usage on schema %I to erp_engine', p_schema);
  execute format('grant select, insert, update, delete on %I.%I to erp_engine', p_schema, p_table);
  execute format('revoke all on %I.%I from public, anon, authenticated', p_schema, p_table);

  execute format('create index if not exists %I on %I.%I (tenant_id)', 'ix_' || p_table || '_tenant_id', p_schema, p_table);

  execute format('drop trigger if exists audit_change on %I.%I', p_schema, p_table);
  execute format(
    'create trigger audit_change after insert or update or delete on %I.%I
       for each row execute function audit.log_change()',
    p_schema, p_table);

  if p_is_child then
    execute format('drop trigger if exists child_lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger child_lifecycle_immutable before insert or update or delete on %I.%I
         for each row execute function core.enforce_child_parent_lifecycle()',
      p_schema, p_table);
  else
    execute format('drop trigger if exists lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger lifecycle_immutable before update or delete on %I.%I
         for each row execute function core.enforce_lifecycle_immutable()',
      p_schema, p_table);
  end if;
end $$;

-- Backfill the child guard onto child tables registered before this
-- migration. Parent tables keep the trigger 0012 attached.
do $$
declare
  r record;
begin
  for r in select table_name from meta.entity where is_child and is_active loop
    perform core.apply_entity_standards(
      split_part(r.table_name, '.', 1), split_part(r.table_name, '.', 2), true);
  end loop;
end $$;

-- The trigger helper must stay out of client hands.
revoke all on function core.enforce_child_parent_lifecycle() from public, anon, authenticated;
