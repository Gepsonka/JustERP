-- 0044: let the lifecycle guard allow ``workflow_state`` (issue #44).
--
-- ``core.enforce_lifecycle_immutable`` (migration 0012) treats every
-- column outside bookkeeping/``docstatus``/``allow_on_submit`` as frozen
-- on submitted and cancelled rows, so a workflow transition that moves
-- ``workflow_state`` alongside ``docstatus`` is rejected by the database.
-- ``workflow_state`` is lifecycle state owned by the engine (it only
-- changes through ``POST .../actions/{action}``): allow it wherever the
-- guard allows ``docstatus``. Forward-only (function replace, existing
-- triggers keep calling it).
--
-- Roll back by hand: re-apply the 0012 definition of the function.

set lock_timeout = '5s';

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
