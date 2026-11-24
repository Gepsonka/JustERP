-- Mark seeded chart accounts (issue #61).
--
-- Other modules may fall back to a seeded account (payments uses the
-- seeded Exchange Gain/Loss account). A code alone is not proof: a tenant
-- may create its own account with the same code. `is_system` marks rows
-- created by the module's seed, so fallbacks can require the seeded row
-- and never silently adopt tenant data.
set lock_timeout = '5s';

alter table accounting.account
  add column if not exists is_system boolean not null default false;

-- Existing installs from this unreleased module: the Exchange Gain/Loss
-- seed is the only account the payments module falls back to.
update accounting.account
  set is_system = true
  where account_code = '5400'
    and account_name = 'Exchange Gain/Loss'
    and root_type = 'Expense'
    and account_type = 'none';
