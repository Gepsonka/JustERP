-- Accounting constraints: finiteness, magnitude and linkage (issue #59 review).
--
-- Forward-only. NaN/Infinity defeat every comparison they touch
-- (`NaN = NaN`, `NaN > 0` in Postgres): a NaN debit/credit pair calls
-- an unbalanced voucher balanced, and the one-side check passes NaN
-- legs. The finiteness checks below make such rows impossible at the
-- database level on every money column of the module. The magnitude
-- checks bound postings to a sane ledger range (numeric(20,4)-style:
-- below 1e16, at most 4 decimal places on base legs). Reversals must
-- link their original (`reversal_of` NOT NULL when `is_reversal`); the
-- posting guard verifies the link itself (migration 0005).
--
-- One-time cleanup first: rows violating the new invariants could be
-- written before these checks existed. Such rows are definitionally
-- invalid (NaN legs can never balance; out-of-range legs can never
-- post), so they are removed and the affected balance-cache rows are
-- recomputed from the remaining entries inline. The module is
-- unreleased (0.1.0 first ships with these checks), so no valid
-- history is touched: only rows failing the new invariants.
alter table accounting.gl_entry disable trigger ledger_immutable;

create temporary table t59_bad_legs on commit drop as
select id, tenant_id, account from accounting.gl_entry
where not (
  debit <> 'NaN'::numeric and debit < 'Infinity'::numeric
    and debit > '-Infinity'::numeric
  and credit <> 'NaN'::numeric and credit < 'Infinity'::numeric
    and credit > '-Infinity'::numeric
  and abs(debit) < 10000000000000000
  and abs(credit) < 10000000000000000
  and debit = round(debit, 4)
  and credit = round(credit, 4)
);

delete from accounting.gl_entry e using t59_bad_legs b where e.id = b.id;

delete from accounting.gl_entry_balance b
using (select distinct tenant_id, account from t59_bad_legs) d
where b.tenant_id = d.tenant_id and b.account = d.account;

insert into accounting.gl_entry_balance
  (tenant_id, name, account, debit, credit, owner_id)
select e.tenant_id,
  'BAL-' || substring(md5(e.tenant_id::text || e.account::text) from 1 for 16),
  e.account, coalesce(sum(e.debit), 0), coalesce(sum(e.credit), 0), null
from accounting.gl_entry e
join (select distinct tenant_id, account from t59_bad_legs) d
  on d.tenant_id = e.tenant_id and d.account = e.account
where e.deleted_at is null
group by e.tenant_id, e.account;

alter table accounting.gl_entry enable trigger ledger_immutable;

-- Draft legs that can never post (same invariants) are removed with
-- their drafts left otherwise intact: submitting then fails loudly
-- instead of carrying unpostable legs. Probe rows already submitted
-- ride along: the child lifecycle guard is lifted for this statement
-- only, on an unreleased module, for rows that fail the new
-- invariants and nothing else.
alter table accounting.journal_entry_line disable trigger child_lifecycle_immutable;
delete from accounting.journal_entry_line
where not (
  debit <> 'NaN'::numeric and debit < 'Infinity'::numeric
    and debit > '-Infinity'::numeric
  and credit <> 'NaN'::numeric and credit < 'Infinity'::numeric
    and credit > '-Infinity'::numeric
  and abs(debit) < 10000000000000000
  and abs(credit) < 10000000000000000
  and debit = round(debit, 4)
  and credit = round(credit, 4)
);
alter table accounting.journal_entry_line enable trigger child_lifecycle_immutable;

-- Finiteness on every money column (NaN and ±Infinity rejected).
alter table accounting.gl_entry
  add constraint ck_gl_entry_amounts_finite
    check (
      debit <> 'NaN'::numeric and debit < 'Infinity'::numeric
        and debit > '-Infinity'::numeric
      and credit <> 'NaN'::numeric and credit < 'Infinity'::numeric
        and credit > '-Infinity'::numeric
      and (transaction_amount is null
        or (transaction_amount <> 'NaN'::numeric
          and transaction_amount < 'Infinity'::numeric
          and transaction_amount > '-Infinity'::numeric))
      and (exchange_rate is null
        or (exchange_rate <> 'NaN'::numeric
          and exchange_rate < 'Infinity'::numeric
          and exchange_rate > '-Infinity'::numeric))
    );

alter table accounting.journal_entry_line
  add constraint ck_journal_entry_line_amounts_finite
    check (
      debit <> 'NaN'::numeric and debit < 'Infinity'::numeric
        and debit > '-Infinity'::numeric
      and credit <> 'NaN'::numeric and credit < 'Infinity'::numeric
        and credit > '-Infinity'::numeric
      and (transaction_amount is null
        or (transaction_amount <> 'NaN'::numeric
          and transaction_amount < 'Infinity'::numeric
          and transaction_amount > '-Infinity'::numeric))
      and (exchange_rate is null
        or (exchange_rate <> 'NaN'::numeric
          and exchange_rate < 'Infinity'::numeric
          and exchange_rate > '-Infinity'::numeric))
    );

-- Magnitude and scale on base legs (both tables): below 1e16 in
-- absolute value, at most 4 decimal places. Currency-specific decimal
-- places (0 for JPY, 2 default) are enforced by the submit path, which
-- knows the currency; the database holds the outer sane bound.
alter table accounting.gl_entry
  add constraint ck_gl_entry_amounts_bounds
    check (
      abs(debit) < 10000000000000000
      and abs(credit) < 10000000000000000
      and debit = round(debit, 4)
      and credit = round(credit, 4)
      and (transaction_amount is null or abs(transaction_amount) < 10000000000000000)
      and (exchange_rate is null or abs(exchange_rate) < 10000000000000000)
    );

alter table accounting.journal_entry_line
  add constraint ck_journal_entry_line_amounts_bounds
    check (
      abs(debit) < 10000000000000000
      and abs(credit) < 10000000000000000
      and debit = round(debit, 4)
      and credit = round(credit, 4)
      and (transaction_amount is null or abs(transaction_amount) < 10000000000000000)
      and (exchange_rate is null or abs(exchange_rate) < 10000000000000000)
    );

-- Reversal linkage: a reversal row must name the entry it cancels.
-- The posting guard (migration 0005) verifies the link points at an
-- opposite-sign row of the same voucher.
alter table accounting.gl_entry
  add constraint ck_gl_entry_reversal_link
    check ((not is_reversal) or (reversal_of is not null));

-- Account guards: posted accounts keep their shape, parents are groups,
-- and nothing with history or children disappears. Posted means any
-- `gl_entry` row for the account (any tenant-scoped check runs as the
-- caller, so cross-tenant postings never interact).
create or replace function accounting.enforce_account_guards()
returns trigger language plpgsql as $$
declare
  v_has_postings boolean;
  v_parent_is_group boolean;
  v_parent_tenant uuid;
begin
  if tg_op = 'DELETE' then
    select exists (
      select 1 from accounting.gl_entry e
      where e.tenant_id = old.tenant_id and e.account = old.id
    ) into v_has_postings;
    if v_has_postings then
      raise exception 'Account % cannot be deleted: it has ledger postings',
        old.account_code
        using errcode = 'P0001',
              hint = 'Disable the account instead of deleting it';
    end if;
    if exists (
      select 1 from accounting.account c
      where c.tenant_id = old.tenant_id and c.parent_account = old.id
        and c.deleted_at is null
    ) then
      raise exception 'Account % cannot be deleted: it has child accounts',
        old.account_code
        using errcode = 'P0001',
              hint = 'Move or delete the children first';
    end if;
    return old;
  end if;
  -- UPDATE: a parent must be a group account of the same tenant.
  if new.parent_account is not null
    and (old.parent_account is null or new.parent_account <> old.parent_account
         or tg_op = 'INSERT') then
    select is_group, tenant_id into v_parent_is_group, v_parent_tenant
      from accounting.account
     where id = new.parent_account and deleted_at is null;
    if not found or v_parent_tenant is distinct from new.tenant_id then
      raise exception 'Account % needs a parent in the same tenant',
        new.account_code
        using errcode = 'P0001',
              hint = 'Parent accounts must belong to the same tenant';
    end if;
    if not coalesce(v_parent_is_group, false) then
      raise exception 'Account % needs a group account as parent',
        new.account_code
        using errcode = 'P0001',
              hint = 'Postings live on leaves; only groups parent children';
    end if;
  end if;
  if tg_op = 'UPDATE' then
    select exists (
      select 1 from accounting.gl_entry e
      where e.tenant_id = new.tenant_id and e.account = new.id
    ) into v_has_postings;
    if v_has_postings then
      if new.is_group is distinct from old.is_group then
        raise exception 'Account % cannot change group state: it has ledger postings',
          new.account_code
          using errcode = 'P0001',
                hint = 'Create a new account instead of reshaping a posted one';
      end if;
      if new.root_type is distinct from old.root_type then
        raise exception 'Account % cannot change root type: it has ledger postings',
          new.account_code
          using errcode = 'P0001',
                hint = 'Create a new account instead of reshaping a posted one';
      end if;
    end if;
  end if;
  return new;
end $$;

drop trigger if exists account_guards_insert on accounting.account;
create trigger account_guards_insert
  before insert on accounting.account
  for each row execute function accounting.enforce_account_guards();

drop trigger if exists account_guards_update on accounting.account;
create trigger account_guards_update
  before update of parent_account, is_group, root_type, deleted_at on accounting.account
  for each row execute function accounting.enforce_account_guards();

drop trigger if exists account_guards_delete on accounting.account;
create trigger account_guards_delete
  before delete on accounting.account
  for each row execute function accounting.enforce_account_guards();

revoke all on function accounting.enforce_account_guards()
  from public, anon, authenticated;

-- Period and year guards: closing state changes only through the module
-- routes (period `is_closed` is read-only in metadata and periods have
-- no generic create/delete grants). The database refuses deleting a
-- closed period, changing the dates of a closed period, and deleting a
-- fiscal year that still has periods.
create or replace function accounting.enforce_period_guards()
returns trigger language plpgsql as $$
begin
  if tg_op = 'DELETE' then
    if coalesce(old.is_closed, false) then
      raise exception 'Fiscal period % cannot be deleted: it is closed',
        old.period_name
        using errcode = 'P0001',
              hint = 'Reopen the period instead of deleting it';
    end if;
    return old;
  end if;
  if tg_op = 'UPDATE'
    and coalesce(old.is_closed, false)
    and (new.start_date is distinct from old.start_date
         or new.end_date is distinct from old.end_date) then
    raise exception 'Fiscal period % cannot change dates: it is closed',
      old.period_name
      using errcode = 'P0001',
            hint = 'Reopen the period instead of editing its dates';
  end if;
  return new;
end $$;

drop trigger if exists period_guards_update on accounting.fiscal_period;
create trigger period_guards_update
  before update of start_date, end_date, deleted_at on accounting.fiscal_period
  for each row execute function accounting.enforce_period_guards();

drop trigger if exists period_guards_delete on accounting.fiscal_period;
create trigger period_guards_delete
  before delete on accounting.fiscal_period
  for each row execute function accounting.enforce_period_guards();

revoke all on function accounting.enforce_period_guards()
  from public, anon, authenticated;

create or replace function accounting.enforce_fiscal_year_delete_guard()
returns trigger language plpgsql as $$
begin
  if exists (
    select 1 from accounting.fiscal_period p
    where p.tenant_id = old.tenant_id and p.fiscal_year = old.id
      and p.deleted_at is null
  ) then
    raise exception 'Fiscal year % cannot be deleted: it still has periods',
      old.year_name
      using errcode = 'P0001',
            hint = 'Delete its periods first';
  end if;
  return old;
end $$;

drop trigger if exists fiscal_year_delete_guard on accounting.fiscal_year;
create trigger fiscal_year_delete_guard
  before delete on accounting.fiscal_year
  for each row execute function accounting.enforce_fiscal_year_delete_guard();

revoke all on function accounting.enforce_fiscal_year_delete_guard()
  from public, anon, authenticated;

-- Fiscal-year overlap guard, race-free: concurrent transactions take a
-- transaction-scoped advisory lock keyed on the tenant before checking
-- (the same pattern as the kernel tree trigger), so two overlapping
-- years can never commit together. Also validates the range itself
-- (end before start, and at most 548 days / ~18 months so a typo cannot
-- generate over a thousand monthly periods): BEFORE-trigger errors fire
-- before the range CHECK, and the API maps them to a 400.
create or replace function accounting.enforce_fiscal_year_no_overlap()
returns trigger language plpgsql as $$
begin
  if new.deleted_at is not null then
    return new;
  end if;
  if new.end_date < new.start_date then
    raise exception 'Fiscal year % ends before it starts',
      new.year_name
      using errcode = 'P0001',
            hint = 'The end date must be on or after the start date';
  end if;
  if new.end_date - new.start_date > 548 then
    raise exception 'Fiscal year % is longer than 18 months',
      new.year_name
      using errcode = 'P0001',
            hint = 'Split longer ranges into yearly fiscal years';
  end if;
  perform pg_advisory_xact_lock(
    hashtext(new.tenant_id::text),
    hashtext('accounting.fiscal_year'));
  if exists (
    select 1 from accounting.fiscal_year other
    where other.tenant_id = new.tenant_id
      and other.id <> new.id
      and other.deleted_at is null
      and daterange(other.start_date, other.end_date, '[]')
        && daterange(new.start_date, new.end_date, '[]')
  ) then
    raise exception 'Fiscal year % overlaps another year of this tenant',
      new.year_name
      using errcode = 'P0001',
            hint = 'Fiscal years of one tenant must not overlap';
  end if;
  return new;
end $$;
