-- Accounting fixup: closings and reversals pass the period guard (issue #59).
--
-- Forward-only fix to 0001: the year-end closing journal posts into its
-- (closed) year by design, and cancelling a voucher appends reversals
-- that carry the original posting date — both refused by the 0001
-- closed-period check. The guard now skips the period check for reversal
-- rows (balanced by construction, the only way to undo) and for rows
-- whose source is a closing Journal Entry (`is_closing_entry` is set
-- only by the year-close path, never by tenants). Ordinary vouchers
-- into closed periods stay rejected; cancelling an old voucher after
-- its period closed still requires reopening first.
create or replace function accounting.enforce_gl_posting_guards()
returns trigger language plpgsql as $$
declare
  v_is_group boolean;
  v_disabled boolean;
  v_account_tenant uuid;
  v_closed boolean;
  v_is_closing boolean;
begin
  select tenant_id, is_group, disabled
    into v_account_tenant, v_is_group, v_disabled
    from accounting.account
   where id = new.account and deleted_at is null;
  if not found or v_account_tenant is distinct from new.tenant_id then
    raise exception 'GL posting refused: the account does not exist in this tenant'
      using errcode = 'P0001',
            hint = 'Post against a live account of the same tenant';
  end if;
  if coalesce(v_is_group, false) then
    raise exception 'GL posting refused: account % is a group',
      new.account
      using errcode = 'P0001',
            hint = 'Post against a leaf account, never a group';
  end if;
  if coalesce(v_disabled, false) then
    raise exception 'GL posting refused: the account is disabled'
      using errcode = 'P0001',
            hint = 'Post against an enabled account';
  end if;
  if not coalesce(new.is_reversal, false) then
    select exists (
      select 1 from accounting.journal_entry j
      where j.id = new.source_id
        and j.tenant_id = new.tenant_id
        and j.is_closing_entry
        and j.deleted_at is null
    ) into v_is_closing;
    if not coalesce(v_is_closing, false) then
      select exists (
        select 1 from accounting.fiscal_period p
        where p.tenant_id = new.tenant_id
          and p.deleted_at is null
          and p.is_closed
          and new.posting_date between p.start_date and p.end_date
      ) into v_closed;
      if v_closed then
        raise exception 'GL posting refused: posting date % falls in a closed period',
          new.posting_date
          using errcode = 'P0001',
                hint = 'Reopen the period or post into an open one';
      end if;
    end if;
  end if;
  return new;
end $$;
