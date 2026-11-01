-- Accounting fixup: reversal-aware leg shape (issue #59).
--
-- Forward-only fix to 0001: reversals negate their originals, so a
-- reversal leg carries a *negative* amount on its posted side — the
-- 0001 `ck_gl_entry_*_non_negative` / `ck_gl_entry_one_side` checks
-- reject every cancel. The replacement `ck_gl_entry_sides` keeps the
-- rule exact at the database level: original rows (`is_reversal =
-- false`, the only shape `post_entries` writes) are positive and
-- one-sided; reversal rows (`is_reversal = true`, the only shape
-- `reverse_entries` writes) are negative and one-sided. The deferred
-- `gl_voucher_balanced` trigger still guards the sums at commit,
-- whatever code posted the rows.

alter table accounting.gl_entry
  drop constraint if exists ck_gl_entry_debit_non_negative,
  drop constraint if exists ck_gl_entry_credit_non_negative,
  drop constraint if exists ck_gl_entry_one_side;

alter table accounting.gl_entry
  add constraint ck_gl_entry_sides
    check (
      (not is_reversal and ((debit > 0 and credit = 0) or (credit > 0 and debit = 0)))
      or (is_reversal and ((debit < 0 and credit = 0) or (credit < 0 and debit = 0)))
    );
