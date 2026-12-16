-- Payments module storage (issue #61, ARCHITECTURE.md §20).
--
-- Strict absence: every table the optional `payments` module owns lives
-- here under schema `payments`. Payment Entry is a submittable document
-- whose allocated child rows settle Sales/Purchase Invoices; submitting
-- posts one balanced voucher through `accounting.posting` and moves each
-- invoice's outstanding amount through the invoicing service. Bank
-- Account, Bank Statement and Bank Statement Line model imported bank
-- statements and their reconciliation against payments.
--
-- Forward-only: created through `core.create_entity_table` so standard
-- columns, grants, lifecycle guards, version bumps and the
-- audit trigger stay consistent. No foreign keys to other modules'
-- tables: accounting and invoicing are hard dependencies of the module
-- at the build level, but their rows are validated through services and
-- the database guards below, never joined into the schema ownership.

set lock_timeout = '5s';

create schema if not exists payments;

-- Finiteness predicate for the money columns below (NaN defeats every
-- comparison it touches). IMMUTABLE so CHECK constraints may use it.
create or replace function payments.is_finite_amount(value numeric)
returns boolean language sql immutable as $$
  select value <> 'NaN'::numeric
    and value < 'Infinity'::numeric
    and value > '-Infinity'::numeric
$$;

revoke all on function payments.is_finite_amount(numeric)
  from public;
grant execute on function payments.is_finite_amount(numeric) to erp_engine;

-- Payment Settings: the per-tenant singleton with the account the
-- unallocated part of a payment posts to (customer advance / supplier
-- advance / clearing). Every field is optional in the database; a
-- payment with no remainder submits without it, a remainder without it
-- is refused with a clear error before anything posts.
select core.create_entity_table('payments', 'payment_settings', false);

alter table payments.payment_settings
  add column advance_account uuid,
  add column exchange_gain_loss_account uuid;

select core.make_singleton('payments', 'payment_settings');

-- Payment Entry: money received from a customer or paid to a supplier.
-- `payment_type` decides the direction and which invoice kind the
-- allocations may name. `status` is server-managed (Draft -> Submitted,
-- Cancelled on cancel); `unallocated_amount` is the part posted to the
-- advance account (read-only, filled at submit).
select core.create_entity_table('payments', 'payment_entry', false);

alter table payments.payment_entry
  add column payment_type text not null default 'Receive'
    constraint ck_payment_entry_type check (payment_type in ('Receive', 'Pay')),
  add column party text not null,
  add column posting_date date not null,
  add column payment_account uuid not null,
  add column bank_account uuid,
  add column amount numeric not null
    constraint ck_payment_entry_amount check (
      payments.is_finite_amount(amount) and amount > 0 and amount < 10000000000000000),
  add column currency_code text not null default 'USD',
  add column exchange_rate numeric
    constraint ck_payment_entry_rate check (
      exchange_rate is null
      or (payments.is_finite_amount(exchange_rate) and exchange_rate > 0)),
  add column base_currency text not null default 'USD',
  add column reference text,
  add column status text not null default 'Draft'
    constraint ck_payment_entry_status
    check (status in ('Draft', 'Submitted', 'Cancelled')),
  add column unallocated_amount numeric not null default 0
    constraint ck_payment_entry_unallocated check (
      payments.is_finite_amount(unallocated_amount)
      and unallocated_amount >= 0
      and unallocated_amount <= amount),
  add column remarks text;

create index if not exists ix_payment_entry_party
  on payments.payment_entry (tenant_id, party);
create index if not exists ix_payment_entry_posting_date
  on payments.payment_entry (tenant_id, posting_date desc);
create index if not exists ix_payment_entry_bank_account
  on payments.payment_entry (tenant_id, bank_account)
  where bank_account is not null;
create index if not exists ix_payment_entry_payment_account
  on payments.payment_entry (tenant_id, payment_account);

-- Payment Allocation: one invoice settled by a payment. `invoice_type`
-- picks the invoice entity; the invoice id stays a plain UUID so the
-- optional payments module never owns the invoice tables. The database
-- guard below refuses a row above the payment amount, above the invoice
-- outstanding amount, a cancelled/draft invoice, or an invoice in
-- another currency, whatever code writes it.
select core.create_entity_table('payments', 'payment_allocation', true);

alter table payments.payment_allocation
  add column invoice_type text not null
    constraint ck_payment_allocation_invoice_type
    check (invoice_type in ('Sales Invoice', 'Purchase Invoice')),
  add column invoice uuid not null,
  add column invoice_name text,
  add column allocated_amount numeric not null
    constraint ck_payment_allocation_amount check (
      payments.is_finite_amount(allocated_amount)
      and allocated_amount > 0
      and allocated_amount < 10000000000000000),
  add column invoice_base_amount numeric not null default 0
    constraint ck_payment_allocation_invoice_base check (
      payments.is_finite_amount(invoice_base_amount)
      and invoice_base_amount >= 0
      and invoice_base_amount < 10000000000000000);

create unique index if not exists uq_payment_allocation_invoice
  on payments.payment_allocation (tenant_id, parent_id, parent_field, invoice)
  where deleted_at is null;
create index if not exists ix_payment_allocation_invoice
  on payments.payment_allocation (tenant_id, invoice);

-- Bank Account: the tenant's real-world bank/cash account, linked to a
-- chart account. `account` is the GL account postings and the
-- reconciliation balance use; `iban`/`account_number` identify it on a
-- statement.
select core.create_entity_table('payments', 'bank_account', false);

alter table payments.bank_account
  add column bank_name text not null,
  add column account_number text,
  add column iban text,
  add column account uuid not null,
  add column currency_code text not null default 'USD',
  add column active boolean not null default true;

create index if not exists ix_bank_account_account
  on payments.bank_account (tenant_id, account);

-- Bank Statement: one imported batch for a bank account. `source_hash`
-- makes re-importing the same file idempotent: the same hash for the
-- same bank account returns the existing statement instead of a copy.
-- `closing_balance` is what the bank says the account held; the
-- reconciliation report compares it with the GL balance.
select core.create_entity_table('payments', 'bank_statement', false);

alter table payments.bank_statement
  add column bank_account uuid not null,
  add column statement_date date not null,
  add column period_start date,
  add column period_end date,
  add column opening_balance numeric not null default 0
    constraint ck_bank_statement_opening check (
      payments.is_finite_amount(opening_balance)
      and abs(opening_balance) < 10000000000000000),
  add column closing_balance numeric not null default 0
    constraint ck_bank_statement_closing check (
      payments.is_finite_amount(closing_balance)
      and abs(closing_balance) < 10000000000000000),
  add column currency_code text not null default 'USD',
  add column source_file_name text,
  add column source_hash text,
  add column imported_at timestamptz not null default now(),
  add constraint ck_bank_statement_period check (
    period_start is null or period_end is null or period_end >= period_start);

create unique index if not exists uq_bank_statement_source
  on payments.bank_statement (tenant_id, bank_account, source_hash)
  where source_hash is not null and deleted_at is null;
create index if not exists ix_bank_statement_date
  on payments.bank_statement (tenant_id, bank_account, statement_date desc);

-- Bank Statement Line: one transaction of an imported statement. The
-- amount is signed (deposit positive, withdrawal negative), `status`
-- moves Unmatched -> Matched, and a matched line is locked by the
-- module's write hook. `fingerprint` deduplicates identical rows on retry.
select core.create_entity_table('payments', 'bank_statement_line', false);

alter table payments.bank_statement_line
  add column bank_account uuid not null,
  add column statement uuid not null,
  add column line_date date not null,
  add column description text not null,
  add column amount numeric not null
    constraint ck_bank_statement_line_amount check (
      payments.is_finite_amount(amount)
      and amount <> 0
      and abs(amount) < 10000000000000000),
  add column currency_code text not null default 'USD',
  add column reference text,
  add column status text not null default 'Unmatched'
    constraint ck_bank_statement_line_status
    check (status in ('Unmatched', 'Matched')),
  add column payment_entry uuid,
  add column matched_amount numeric not null default 0
    constraint ck_bank_statement_line_matched check (
      payments.is_finite_amount(matched_amount)
      and matched_amount >= 0
      and matched_amount <= abs(amount)),
  add column fingerprint text not null;

create unique index if not exists uq_bank_statement_line_fingerprint
  on payments.bank_statement_line (tenant_id, bank_account, fingerprint)
  where deleted_at is null;
create index if not exists ix_bank_statement_line_status
  on payments.bank_statement_line (tenant_id, statement, status);
create index if not exists ix_bank_statement_line_payment
  on payments.bank_statement_line (tenant_id, payment_entry)
  where payment_entry is not null;

-- The allocation guard (payment amount, invoice outstanding amount,
-- lifecycle and currency) and the matched statement line lock are the
-- module's after-write hooks (`erp_payments.guards`, issue #359), not
-- triggers: Postgres is plain storage (epic #364).
