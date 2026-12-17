---
title: "Ledger rebuild"
sidebar_position: 7
---

# Ledger rebuild runbook

Balance caches (`<table>_balance`) are derived from ledger entries and
can be recomputed at any time (`ARCHITECTURE.md` §20, issue #46). This
page covers operating the rebuild for contributors and self-hosters; the
module-author side (declaring a ledger, posting, reversing) lives in the
[public authoring guide](/authoring/ledgers).

## What runs when

- **Every posting** updates the cache in the same transaction as the
  entries (`erp_core.ledger.post_entries`, per-dimension advisory locks),
  so the cache is exact in the steady state.
- **Nightly at 04:00** the `ledger.rebuild_balances` worker job
  (`apps/worker/src/erp_worker/ledger.py`) fans out once per active
  tenant and recomputes every ledger of that tenant. The run is
  tenant-scoped and idempotent: a second run reports zero drift.
- **On demand** (after a suspected drift, or after backfilling entries by
  hand — which the kernel's append-only ledger rule normally forbids), enqueue
  or call the job with `entity` set to one ledger entity key to limit the
  run to that ledger.

## Reading the report

The job returns per-ledger drift plus a total:

```json
{
  "entities": [
    {
      "entity": "inventory.StockEntry",
      "checked": 128,
      "inserted": 1,
      "updated": 0,
      "deleted": 0,
      "fixed": 1
    }
  ],
  "fixed": 1
}
```

`checked` counts the dimension combinations in the union of entries and
cache; `inserted` / `updated` / `deleted` count the cache rows written or
removed to reproduce the entries exactly; `fixed` is their sum. Any
nonzero `fixed` on a routine nightly run means the cache had drifted from
its entries — investigate how (direct writes bypassing `post_entries`
cannot happen through the API, which refuses ledger writes with a 400,
but a privileged database session can) before trusting the numbers.

## Guarantees

- The job only ever writes **balance tables**, never ledger rows. The
  kernel's ledger rule (`erp_core.kernel.document_guards`, a write hook)
  rejects `UPDATE` and `DELETE` of entry rows on every path through the
  data layer, the job's included.
- Rebuild takes the ledger's entity-level advisory lock, which postings
  also take before their per-dimension locks (always in that order), so a
  posting racing the rebuild cannot leave the cache half-applied: it
  either lands fully before the aggregate or fully after, and the next
  run converges anyway.
- Zero-sum combinations (posted then fully reversed) keep their cache row
  at zero; cache rows with no entries behind them are deleted.
- Voucher-detail (`extra`) columns never enter the cache: the rebuild
  aggregates the declared amounts per dimension only, so adding a detail
  field to a ledger entity changes no cache shape and no rebuild query.
