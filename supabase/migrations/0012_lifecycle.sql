-- Document lifecycle: submit/cancel/amend with database-enforced immutability
-- (ARCHITECTURE.md §11, §19, issue #23). Forward-only.
--
-- * `meta.field.allow_on_submit` flags the fields that stay editable after
--   submit (§11); the API syncs it from `allow_on_submit: true` in YAML.
-- * `core.enforce_lifecycle_immutable()` is a BEFORE UPDATE OR DELETE
--   trigger on every parent entity table: drafts (docstatus 0) stay fully
--   editable, submitted documents (1) accept only docstatus transitions,
--   bookkeeping, and `allow_on_submit` fields, and cancelled documents (2)
--   are frozen except for the soft-delete stamp. Deletes are draft-only.
-- * `core.apply_entity_standards` attaches the trigger, so tables created
--   later through `core.create_entity_table` are guarded automatically.
set lock_timeout = '5s';

-- Field flag the trigger and the API read (§11).
alter table meta.field
  add column if not exists allow_on_submit boolean not null default false;

-- Immutability guard for parent entity tables (§19). Runs as the caller
-- (the engine): it reads the global catalog, which is engine-only, so no
-- SECURITY DEFINER is needed. Tables with no `meta.entity` row (scratch
-- schemas, not-yet-synced modules) stay permissive and return NEW.
create or replace function core.enforce_lifecycle_immutable()
returns trigger language plpgsql as $$
declare
  v_entity_key text;
  v_allowed_columns text[];
  v_allowed_custom text[];
  v_bookkeeping constant text[] := array['version', 'modified_at', 'modified_by'];
  v_top_allowed text[];
begin
  if tg_op = 'DELETE' then
    if old.docstatus <> 0 then
      raise exception 'Cannot delete %.% document: only drafts can be deleted',
        tg_table_schema, tg_table_name
        using errcode = 'P0001', hint = 'Cancel a submitted document first',
              detail = format('docstatus=%s', old.docstatus);
    end if;
    return old;
  end if;

  select key into v_entity_key from meta.entity
    where table_name = tg_table_schema || '.' || tg_table_name;
  if not found then
    return new;
  end if;

  select coalesce(array_agg(fieldname) filter (where storage = 'column'), '{}'),
         coalesce(array_agg(fieldname) filter (where storage = 'custom'), '{}')
    into v_allowed_columns, v_allowed_custom
    from meta.field
    where entity_key = v_entity_key and allow_on_submit and is_active;

  if old.docstatus = 0 then
    if new.docstatus not in (0, 1) then
      raise exception 'Invalid %.% lifecycle transition: draft to docstatus %',
        tg_table_schema, tg_table_name, new.docstatus
        using errcode = 'P0001', hint = 'Submit a draft before cancelling it',
              detail = format('docstatus %s -> %s', old.docstatus, new.docstatus);
    end if;
    return new;
  end if;

  if old.docstatus = 1 then
    if new.docstatus not in (1, 2) then
      raise exception 'Invalid %.% lifecycle transition: submitted to docstatus %',
        tg_table_schema, tg_table_name, new.docstatus
        using errcode = 'P0001', hint = 'Cancel a submitted document; it cannot return to draft',
              detail = format('docstatus %s -> %s', old.docstatus, new.docstatus);
    end if;
    if new.docstatus = 2 then
      -- Cancel touches lifecycle state and bookkeeping only (§11).
      v_top_allowed := v_bookkeeping || array['docstatus'];
      if (to_jsonb(old) - v_top_allowed - 'custom')
         is distinct from (to_jsonb(new) - v_top_allowed - 'custom')
         or (old.custom is distinct from new.custom) then
        raise exception 'Cannot change %.% document on cancel: only lifecycle state may change',
          tg_table_schema, tg_table_name
          using errcode = 'P0001', hint = 'Edit allow_on_submit fields before cancelling';
      end if;
      return new;
    end if;
    -- Submitted: only allow_on_submit fields plus bookkeeping may change.
    v_top_allowed := v_bookkeeping || v_allowed_columns;
    if (to_jsonb(old) - v_top_allowed - 'custom')
       is distinct from (to_jsonb(new) - v_top_allowed - 'custom') then
      raise exception 'Cannot change %.% document: it is submitted and immutable',
        tg_table_schema, tg_table_name
        using errcode = 'P0001', hint = 'Only allow_on_submit fields may change after submit';
    end if;
    if ((old.custom - v_allowed_custom) is distinct from (new.custom - v_allowed_custom)) then
      raise exception 'Cannot change %.% document: it is submitted and immutable',
        tg_table_schema, tg_table_name
        using errcode = 'P0001', hint = 'Only allow_on_submit fields may change after submit';
    end if;
    return new;
  end if;

  -- Cancelled documents are fully read-only except the soft-delete stamp.
  if new.docstatus <> 2 then
    raise exception 'Invalid %.% lifecycle transition: cancelled to docstatus %',
      tg_table_schema, tg_table_name, new.docstatus
      using errcode = 'P0001', hint = 'Amend a cancelled document instead of editing it',
            detail = format('docstatus %s -> %s', old.docstatus, new.docstatus);
  end if;
  v_top_allowed := v_bookkeeping || array['deleted_at'];
  if (to_jsonb(old) - v_top_allowed - 'custom')
     is distinct from (to_jsonb(new) - v_top_allowed - 'custom')
     or (old.custom is distinct from new.custom) then
    raise exception 'Cannot change %.% document: it is cancelled and read-only',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Amend a cancelled document instead of editing it';
  end if;
  return new;
end $$;

-- Attach the lifecycle guard alongside the audit trigger. Child rows have
-- no independent lifecycle in v0 (the API never writes them), so only
-- parent tables get the trigger.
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

  if not p_is_child then
    execute format('drop trigger if exists lifecycle_immutable on %I.%I', p_schema, p_table);
    execute format(
      'create trigger lifecycle_immutable before update or delete on %I.%I
         for each row execute function core.enforce_lifecycle_immutable()',
      p_schema, p_table);
  end if;
end $$;

-- Backfill the trigger onto tables created before this migration
-- (e.g. production). Fresh databases get it through
-- `core.create_entity_table` at module install, which calls the updated
-- helper above. Guarded: platform migrations apply before module tables
-- exist, so only touch tables that are already there.
do $$
begin
  if to_regclass('core.company') is not null then
    perform core.apply_entity_standards('core', 'company', false);
  end if;
  if to_regclass('crm.customer') is not null then
    perform core.apply_entity_standards('crm', 'customer', false);
  end if;
end $$;

-- The trigger helper must stay out of client hands.
revoke all on function core.enforce_lifecycle_immutable() from public, anon, authenticated;
