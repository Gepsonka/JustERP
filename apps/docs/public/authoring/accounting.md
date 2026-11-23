---
title: "Posting to the general ledger"
sidebar_position: 7
---

# Posting to the general ledger

Other modules never write the ledger tables directly. They validate
their voucher, then post it through the `accounting.posting` service —
the same service the module's own routes use, so the API and every
consumer can never disagree about a balance. Sales and purchase
invoices already arrive through it (see [Invoicing: what it
posts](./invoicing.md)); payments follow.

## The contract

Resolve the service through the registry and degrade when the module
is absent (`ARCHITECTURE.md` §9.12) — never `import erp_accounting`,
which fails wherever the optional module is not installed. Lines are
plain mappings, so the call site stays import-free:

```python
from decimal import Decimal

service = ctx.services.optional("accounting.posting")
if service is None:
    # Accounting is not enabled for this tenant: skip posting and
    # leave the document unposted instead of failing it.
    return
await service.post_voucher(
    connection,
    tenant_id=tenant_id,
    voucher_type="sales.SalesInvoice",  # your entity key
    voucher_id=invoice_id,  # your document id
    posting_date=invoice_date,
    lines=[
        {"account": str(receivable_id), "debit": "100", "credit": "0"},
        {"account": str(sales_id), "debit": "0", "credit": "100"},
    ],
)
```

Line keys mirror the `GLVoucherLine` dataclass (`account` or
`account_id`, `debit`/`credit` as Decimal, str or int — never float —
plus the optional `transaction_currency`/`transaction_amount`/
`exchange_rate`/`party_type`/`party`/`remarks`); amounts arrive
coerced and validated exactly like dataclass legs. Reads return frozen
dataclasses (`TrialBalanceRow` with `account`, codes, names and Decimal
legs; `get_balance`/`get_subtree_balance` return Decimal nets).

Rules, enforced in the service and re-checked by the database at
commit:

- Every line names a live, enabled **leaf** account with exactly one of
  `debit` / `credit` non-zero (both finite, non-negative, exact
  decimals). At most 1000 lines per voucher.
- Amounts fit their currency's decimal places (from
  `masterdata.currency` when enabled, else 2) and stay below 1e16 with
  at most 4 decimals; the API serializes them with `format(d, 'f')`,
  never exponent notation.
- The voucher balances: total debits equal total credits. A partially
  posted or unbalanced voucher **cannot commit** — the deferred
  `gl_voucher_balanced` constraint trigger refuses it whatever code
  posted the rows.
- The posting date must fall in an open period of a configured fiscal
  year (closed periods and years refuse at the database level, and
  postings outside every year are refused once any year exists).
- Money is `numeric`, never float; amounts cross the API as strings.
  When the money moved in another currency than base, set
  `transaction_currency` (ISO code), `transaction_amount` and
  `exchange_rate` alongside the base-currency legs.

Per-currency balance rule: the voucher balances in base currency, and
in addition every foreign-currency leg must convert to its base leg
within one smallest unit — `round(abs(base − round(amount × rate,
places)), places) = 0` — and its currency must match the account's
currency when the account names one. The database holds the same rule,
resolving places from masterdata when present (else 2).

Gate on the feature and degrade when it is absent (`ARCHITECTURE.md`
§9.12): declare a `uses` entry for `accounting.posting` with a `skip`
fallback, and check `ctx.features.available("accounting.posting")`
before calling — without the module, skip posting instead of failing
the document.

## Reading balances

```python
net = await service.get_balance(connection, tenant_id=tenant_id, account=account_id)
subtree = await service.get_subtree_balance(connection, tenant_id=tenant_id, account=group_id)
rows = await service.get_trial_balance(
    connection, tenant_id=tenant_id, as_of=end_date, fiscal_year_id=year_id
)
```

- `get_balance` answers from the balance cache (debit minus credit).
- `get_subtree_balance` sums an account and everything below it with
  the same recursive CTE the `descendant_of` filter compiles to.
- `get_trial_balance` sums posted entries (not the cache) so a period
  or as-of date filters exactly; its column totals always agree.

Cancelling a source document appends reversals through
`erp_core.ledger.reverse_entries` (idempotent) — never an `UPDATE`.
Balances are a cache: anything they hold, `ledger.rebuild_balances`
recomputes from the entries.
