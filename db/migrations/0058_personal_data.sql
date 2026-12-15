-- 0058: `personal_data` field flag and the anonymization exception (issue #71).
--
-- GDPR access/anonymization support (ARCHITECTURE.md §19) needs two
-- small kernel additions; anonymization itself lives in an optional
-- module, which the kernel never imports (§9.11):
--
-- * `meta.field.personal_data` flags the fields that hold personal data.
--   The metadata sync carries it from `personal_data: true` in entity YAML
--   (default false), and the metadata compiler serves it on the compiled
--   field (`GET /api/v1/meta/{entity}`), where the anonymization service reads
--   it. Only the flag is kernel: no kernel code names any module.
-- * `core.enforce_lifecycle_immutable` (migrations 0012, 0046) honours a
--   transaction-local `app.anonymize_entity` setting as the ONLY
--   exception to submitted/cancelled immutability: when the setting equals
--   the entity key being updated, exactly the `personal_data` column/custom
--   values — plus the engine bookkeeping the write path always stamps —
--   may change, with `docstatus` pinned. Every other column (ledger amounts
--   included) falls through to the standard immutability errors. The
--   anonymization service sets the GUC after checking the explicit
--   compliance permission; no API endpoint exposes `set_config`, and
--   client roles hold no grants on business tables, so a client cannot set
--   it through the API.
--
-- Forward-only (function replace, existing triggers keep calling it).
-- Roll back by hand: drop the column and re-apply the 0046
-- definition of the function.

set lock_timeout = '5s';

-- Field flag the metadata sync and the compiler read (§19).
alter table meta.field
  add column if not exists personal_data boolean not null default false;

comment on column meta.field.personal_data is
  'GDPR flag (issue #71): the field holds personal data and is replaced by the anonymization service.';

create or replace function core.enforce_lifecycle_immutable()
returns trigger language plpgsql as $$
declare
  v_entity_key text;
  v_allowed_columns text[];
  v_allowed_custom text[];
  v_personal_columns text[];
  v_personal_custom text[];
  v_tenant_personal_custom text[];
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

  -- Anonymization exception (§19, issue #71): the ONLY exception to
  -- submitted/cancelled immutability. The anonymization service
  -- sets `app.anonymize_entity` to the entity key transaction-locally
  -- after checking the explicit compliance permission; the guard then
  -- allows exactly the `personal_data` columns and custom keys (plus the
  -- bookkeeping the write path always stamps) to change, with `docstatus`
  -- pinned. Anything else — ledger amounts included — falls through to
  -- the standard immutability errors below. Deletes stay rejected above.
  if tg_op = 'UPDATE'
    and old.docstatus in (1, 2)
    and new.docstatus = old.docstatus
    and nullif(current_setting('app.anonymize_entity', true), '') = v_entity_key
  then
    select coalesce(array_agg(fieldname) filter (where storage = 'column'), '{}'),
           coalesce(array_agg(fieldname) filter (where storage = 'custom'), '{}')
      into v_personal_columns, v_personal_custom
      from meta.field
      where entity_key = v_entity_key and personal_data and is_active;
    -- Tenant-declared custom fields (meta.customization, tenant-scoped by
    -- the engine) flagged personal_data join the allowed custom keys.
    select coalesce(array_agg(payload->>'name'), '{}')
      into v_tenant_personal_custom
      from meta.customization
      where target = v_entity_key
        and kind = 'custom_field'
        and (payload->>'personal_data') = 'true';
    v_personal_custom := v_personal_custom || v_tenant_personal_custom;
    v_top_allowed := v_bookkeeping || v_personal_columns;
    if (to_jsonb(old) - v_top_allowed - 'custom')
       is distinct from (to_jsonb(new) - v_top_allowed - 'custom')
       or ((old.custom - v_personal_custom) is distinct from (new.custom - v_personal_custom)) then
      -- Not a pure anonymization write: fall through to the standard
      -- immutability errors so the failure names the rule, not the job.
      null;
    else
      return new;
    end if;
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
      -- Cancel touches lifecycle state and bookkeeping only (§11, §16).
      v_top_allowed := v_bookkeeping || array['docstatus', 'workflow_state'];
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
    -- ``workflow_state`` is engine-owned lifecycle state (§16).
    v_top_allowed := v_bookkeeping || v_allowed_columns || array['workflow_state'];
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
  v_top_allowed := v_bookkeeping || array['deleted_at', 'workflow_state'];
  if (to_jsonb(old) - v_top_allowed - 'custom')
     is distinct from (to_jsonb(new) - v_top_allowed - 'custom')
     or (old.custom is distinct from new.custom) then
    raise exception 'Cannot change %.% document: it is cancelled and read-only',
      tg_table_schema, tg_table_name
      using errcode = 'P0001', hint = 'Amend a cancelled document instead of editing it';
  end if;
  return new;
end $$;

-- The anonymization service scrubs superseded personal values out of
-- `audit.change_log` diffs (section 19): the engine needs UPDATE on the
-- `diff` column only. The grant names the column, and the trigger below
-- additionally requires the transaction-local anonymization setting and
-- rejects any change outside `diff` -- even the engine cannot rewrite
-- who did what and when. No other writer updates the audit trail (the
-- log trigger only inserts), and client roles keep no grant at all.
grant select, insert on audit.change_log to erp_engine;
grant update (diff) on audit.change_log to erp_engine;

-- Scrub guard: `audit.change_log` rows accept UPDATEs only from the
-- anonymization service (setting present) and only on the `diff`
-- column. The column grant above is the first gate; this trigger is the
-- second, so a compromised engine session without the setting still
-- cannot touch history.
create or replace function audit.reject_unsafe_change_log_update()
returns trigger language plpgsql as $$
begin
  if nullif(current_setting('app.anonymize_entity', true), '') is null then
    raise exception 'audit.change_log may only be updated by the anonymization service'
      using errcode = 'P0001',
            hint = 'Anonymization sets app.anonymize_entity transaction-locally;'
              ' nothing else updates the audit trail';
  end if;
  if (to_jsonb(old) - 'diff') is distinct from (to_jsonb(new) - 'diff') then
    raise exception 'audit.change_log updates may only rewrite the diff'
      using errcode = 'P0001',
            hint = 'Actor, action, entity and timestamps are immutable';
  end if;
  return new;
end $$;

drop trigger if exists change_log_scrub_guard on audit.change_log;
create trigger change_log_scrub_guard
  before update on audit.change_log
  for each row execute function audit.reject_unsafe_change_log_update();
revoke all on function audit.reject_unsafe_change_log_update() from public;

-- The trigger helper must stay out of client hands (as in 0012).
revoke all on function core.enforce_lifecycle_immutable() from public;

-- The child-table guard (`core.enforce_child_parent_lifecycle`,
-- migration 0013) rejects every write to the rows of a submitted or
-- cancelled parent. Anonymization must reach personal values on child
-- rows too, under the same rule: when `app.anonymize_entity` names
-- the child entity itself, personal_data column/custom-only changes
-- (plus engine bookkeeping) go through; everything else still needs a
-- draft parent. The anonymization service sets the setting per entity as it
-- walks the scope, so parents and children each pass their own guard.
create or replace function core.enforce_child_parent_lifecycle()
returns trigger language plpgsql as $$
declare
  v_child_key text;
  v_parent_table text;
  v_parent_schema text;
  v_parent_name text;
  v_parent_id uuid;
  v_tenant_id uuid;
  v_parent_field text;
  v_docstatus smallint;
  v_personal_columns text[];
  v_personal_custom text[];
  v_bookkeeping constant text[] := array['version', 'modified_at', 'modified_by'];
  v_top_allowed text[];
begin
  if tg_op = 'DELETE' then
    v_parent_id := old.parent_id;
    v_tenant_id := old.tenant_id;
    v_parent_field := old.parent_field;
  else
    v_parent_id := new.parent_id;
    v_tenant_id := new.tenant_id;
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
  -- The parent is looked up in the child row's own tenant: without RLS
  -- (issue #343) the tenant predicate is what keeps a child from attaching
  -- to another tenant's document.
  execute format('select docstatus from %I.%I where tenant_id = $2 and id = $1',
    v_parent_schema, v_parent_name)
    into v_docstatus using v_parent_id, v_tenant_id;
  -- FOUND is unreliable after EXECUTE ... INTO (migration 0014), so test
  -- the NOT NULL column for NULL instead: no row means an orphan (or
  -- cross-tenant) parent reference.
  if v_docstatus is null then
    raise foreign_key_violation using
      message = format('Child row in %I.%I has no parent %I.%I row %L',
        tg_table_schema, tg_table_name, v_parent_schema, v_parent_name, v_parent_id),
      hint = 'Write child rows through the parent document so the parent is saved first';
  end if;

  -- Anonymization exception (§19, issue #71): the child-table half of the
  -- ONLY trigger exception. The anonymization service sets the setting to the
  -- child entity key while it walks that entity, and the guard then
  -- allows exactly the `personal_data` columns and custom keys to change.
  if tg_op = 'UPDATE'
    and v_docstatus <> 0
    and nullif(current_setting('app.anonymize_entity', true), '') = v_child_key
  then
    select coalesce(array_agg(fieldname) filter (where storage = 'column'), '{}'),
           coalesce(array_agg(fieldname) filter (where storage = 'custom'), '{}')
      into v_personal_columns, v_personal_custom
      from meta.field
      where entity_key = v_child_key and personal_data and is_active;
    v_top_allowed := v_bookkeeping || v_personal_columns;
    if (to_jsonb(old) - v_top_allowed - 'custom')
       is distinct from (to_jsonb(new) - v_top_allowed - 'custom')
       or ((old.custom - v_personal_custom) is distinct from (new.custom - v_personal_custom)) then
      -- Not a pure anonymization write: fall through to the standard
      -- parent-lifecycle error below.
      null;
    else
      return new;
    end if;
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

-- The child guard helper must stay out of client hands (as in 0012).
revoke all on function core.enforce_child_parent_lifecycle() from public;
