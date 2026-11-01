-- 0056: `personal_data` field flag and the anonymization exception (issue #71).
--
-- GDPR access/anonymization support (ARCHITECTURE.md §19) needs two small
-- kernel additions; everything else lives in the optional `compliance`
-- module, which the kernel never imports (§9.11):
--
-- * `meta.field.personal_data` flags the fields that hold personal data.
--   The metadata sync carries it from `personal_data: true` in entity YAML
--   (default false), and the metadata compiler serves it on the compiled
--   field (`GET /api/v1/meta/{entity}`), where the compliance anonymization
--   job reads it. Only the flag is kernel: no kernel code names the module.
-- * `core.enforce_lifecycle_immutable` (migrations 0012, 0046) honours a
--   transaction-local `compliance.anonymization` setting as the ONLY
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
-- Roll back by hand: drop the column default use and re-apply the 0046
-- definition of the function.

set lock_timeout = '5s';

-- Field flag the metadata sync and the compiler read (§19).
alter table meta.field
  add column if not exists personal_data boolean not null default false;

comment on column meta.field.personal_data is
  'GDPR flag (issue #71): the field holds personal data and is replaced by the compliance anonymization job.';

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
  -- submitted/cancelled immutability. The compliance anonymization job
  -- sets `compliance.anonymization` to the entity key transaction-locally
  -- after checking the explicit compliance permission; the guard then
  -- allows exactly the `personal_data` columns and custom keys (plus the
  -- bookkeeping the write path always stamps) to change, with `docstatus`
  -- pinned. Anything else — ledger amounts included — falls through to
  -- the standard immutability errors below. Deletes stay rejected above.
  if tg_op = 'UPDATE'
    and old.docstatus in (1, 2)
    and new.docstatus = old.docstatus
    and nullif(current_setting('compliance.anonymization', true), '') = v_entity_key
  then
    select coalesce(array_agg(fieldname) filter (where storage = 'column'), '{}'),
           coalesce(array_agg(fieldname) filter (where storage = 'custom'), '{}')
      into v_personal_columns, v_personal_custom
      from meta.field
      where entity_key = v_entity_key and personal_data and is_active;
    -- Tenant-declared custom fields (meta.customization, tenant-scoped by
    -- RLS) flagged personal_data join the allowed custom keys.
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

-- The trigger helper must stay out of client hands (as in 0012).
revoke all on function core.enforce_lifecycle_immutable() from public, anon, authenticated;
