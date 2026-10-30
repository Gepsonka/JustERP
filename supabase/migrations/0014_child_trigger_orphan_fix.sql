-- Fix the orphan-row check in `core.enforce_child_parent_lifecycle()` (issue #24).
-- Forward-only follow-up to 0013: the `IF NOT FOUND` test after
-- `EXECUTE ... INTO v_docstatus` is unreliable — when the dynamic query
-- returns no rows, FOUND can stay true from the earlier catalog
-- `SELECT ... INTO`, so orphan child rows slipped through as permissive
-- instead of raising 23503. `docstatus` is NOT NULL, so a NULL target
-- unambiguously means "no parent row". Static `SELECT ... INTO` checks
-- elsewhere in this function are unaffected.
set lock_timeout = '5s';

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
  -- FOUND is unreliable after EXECUTE ... INTO, so test the NOT NULL
  -- column for NULL instead: no row means an orphan (or cross-tenant)
  -- parent reference.
  if v_docstatus is null then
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
