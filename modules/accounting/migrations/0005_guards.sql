-- Accounting posting guards, hardened (issue #59 review).
--
-- Forward-only rewrite of `enforce_gl_posting_guards` (0001, 0003):
--
-- * Reversals are checked like originals. They skip only the
--   group/disabled account checks (an already posted voucher must always
--   be reversible); the closed-period, closed-year and linkage checks
--   apply to them, so cancelling a voucher of a closed period requires
--   reopening first. Crafted `is_reversal` rows without a real original
--   fail the linkage check (migration 0004 already forces
--   `reversal_of` NOT NULL).
-- * The closing-journal exemption is narrow: the source must be the
--   year's closing Journal Entry (`is_closing_entry`, set only by the
--   year-close path) and the posting date must equal that year's end
--   date. Everything else into closed dates stays refused.
-- * Closed fiscal years refuse postings even where no closed period
--   covers the date (a year closed with zero periods, or a reopened
--   period of a closed year).
-- * Multi-currency legs are cross-checked: a line carrying a transaction
--   currency, amount and rate must convert to its base leg within one
--   smallest unit (currency places from masterdata when that module is
--   present, else 2), and the transaction currency must match the
--   account's currency when the account names one.
-- * The covering period row is locked `FOR SHARE`: a concurrent closer
--   (`FOR UPDATE` in the close route) blocks until the posting commits,
--   and a posting blocks until a concurrent close commits — then sees
--   the closed flag and refuses. Plain `exists` checks race; locks do
--   not.
create or replace function accounting.enforce_gl_posting_guards()
returns trigger language plpgsql as $$
declare
  v_account_tenant uuid;
  v_is_group boolean;
  v_disabled boolean;
  v_account_currency text;
  v_original accounting.gl_entry%rowtype;
  v_period_is_closed boolean;
  v_year_id uuid;
  v_year_closed boolean;
  v_year_end date;
  v_is_closing boolean;
  v_places int := 2;
  v_base numeric;
  v_expected numeric;
begin
  -- The account must be a live row of the same tenant (missing, deleted
  -- and foreign accounts fail the same way, so existence in another
  -- tenant never leaks).
  select tenant_id, is_group, disabled, currency
    into v_account_tenant, v_is_group, v_disabled, v_account_currency
    from accounting.account
   where id = new.account and deleted_at is null;
  if not found or v_account_tenant is distinct from new.tenant_id then
    raise exception 'GL posting refused: the account does not exist in this tenant'
      using errcode = 'P0001',
            hint = 'Post against a live account of the same tenant';
  end if;
  -- Reversals skip the group/disabled checks (posted history must stay
  -- reversible); originals keep them.
  if not coalesce(new.is_reversal, false) then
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
  end if;
  -- Reversal linkage: the original must be a live row of the same
  -- tenant and voucher with exactly the negated amounts.
  if coalesce(new.is_reversal, false) then
    select * into v_original from accounting.gl_entry
     where id = new.reversal_of and tenant_id = new.tenant_id;
    if not found
      or coalesce(v_original.is_reversal, false)
      or v_original.source_entity is distinct from new.source_entity
      or v_original.source_id is distinct from new.source_id
      or v_original.account is distinct from new.account
      or v_original.debit <> -new.debit
      or v_original.credit <> -new.credit then
      raise exception 'GL posting refused: the reversal does not match its original'
        using errcode = 'P0001',
              hint = 'Reverse through the ledger service, never bare rows';
    end if;
  end if;
  -- The closing-journal exemption is narrow: a closing Journal Entry
  -- posting exactly on its fiscal year's end date. The flag is set only
  -- by the year-close path on a draft (read-only in metadata, frozen
  -- after submit), never by tenants.
  v_is_closing := false;
  if new.source_entity = 'accounting.JournalEntry' and new.source_id is not null then
    select j.is_closing_entry and new.posting_date = y.end_date
      into v_is_closing
      from accounting.journal_entry j
      join accounting.fiscal_year y on y.id = j.fiscal_year
     where j.id = new.source_id
       and j.tenant_id = new.tenant_id
       and j.deleted_at is null
       and y.tenant_id = new.tenant_id
       and y.deleted_at is null;
    v_is_closing := coalesce(v_is_closing, false);
  end if;
  if not v_is_closing then
    -- Closed periods refuse (the covering row stays share-locked for
    -- the transaction, so a concurrent close cannot slip in between).
    select p.is_closed into v_period_is_closed
      from accounting.fiscal_period p
     where p.tenant_id = new.tenant_id
       and p.deleted_at is null
       and new.posting_date between p.start_date and p.end_date
     order by p.start_date limit 1
     for share;
    if coalesce(v_period_is_closed, false) then
      raise exception 'GL posting refused: posting date % falls in a closed period',
        new.posting_date
        using errcode = 'P0001',
              hint = 'Reopen the period or post into an open one';
    end if;
    -- Closed fiscal years refuse, even with no periods generated.
    select y.id, y.is_closed into v_year_id, v_year_closed
      from accounting.fiscal_year y
     where y.tenant_id = new.tenant_id
       and y.deleted_at is null
       and new.posting_date between y.start_date and y.end_date
     order by y.start_date limit 1;
    if coalesce(v_year_closed, false) then
      raise exception 'GL posting refused: posting date % falls in a closed fiscal year',
        new.posting_date
        using errcode = 'P0001',
              hint = 'Reopen the fiscal year or post into an open one';
    end if;
  end if;
  -- Transaction currency must match the account's currency when the
  -- account names one.
  if new.transaction_currency is not null
    and v_account_currency is not null
    and upper(new.transaction_currency) <> upper(v_account_currency) then
    raise exception 'GL posting refused: the transaction currency % does not match the account currency %',
      new.transaction_currency, v_account_currency
      using errcode = 'P0001',
            hint = 'Post foreign-currency legs against matching accounts';
  end if;
  -- Multi-currency legs must convert to the base leg within one
  -- smallest unit (currency places from masterdata when present).
  if new.transaction_currency is not null
    and new.transaction_amount is not null
    and new.exchange_rate is not null then
    begin
      select decimal_places into v_places from masterdata.currency
       where tenant_id = new.tenant_id
         and code = upper(new.transaction_currency)
         and active and deleted_at is null;
      if not found then
        v_places := 2;
      end if;
    exception when undefined_table then
      v_places := 2;
    end;
    v_base := abs(new.debit - new.credit);
    v_expected := round(new.transaction_amount * new.exchange_rate, v_places);
    if round(abs(v_base - v_expected), v_places) <> 0 then
      raise exception 'GL posting refused: the transaction amount % at rate % does not convert to the base amount %',
        new.transaction_amount, new.exchange_rate, v_base
        using errcode = 'P0001',
              hint = 'Convert transaction legs at the posting rate';
    end if;
  end if;
  return new;
end $$;
