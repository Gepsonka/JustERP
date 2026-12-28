---
title: "Runbook: naming series"
sidebar_position: 1
---

# Runbook: naming series

Document names (`SO-2026-00042`) come from a **naming series** declared in
entity metadata (`ARCHITECTURE.md` §20). The engine allocates each name from
a per-tenant counter row in `core.naming_counter`, so concurrent creates
never produce duplicates.

## Declaring a series

```python
# modules/<module>/src/<package>/definitions/order.py, in the class of the entity
naming = Naming(series="SO-.YYYY.-.#####", gap_free=False)
```

A series is a sequence of `.`-separated parts — the dots are separators and
are never rendered. Each part is one of:

| Part          | Meaning                                                                           | Example                                  |
| ------------- | --------------------------------------------------------------------------------- | ---------------------------------------- |
| `#`, `#####`  | Counter: the zero-padded sequence number (exactly one per series)                 | `#####` → `00042`                        |
| `YYYY`        | Four-digit year                                                                   | `2026`                                   |
| `YY`          | Two-digit year                                                                    | `26`                                     |
| `MM`          | Two-digit month                                                                   | `03`                                     |
| `DD`          | Two-digit day                                                                     | `07`                                     |
| `{field}`     | The document's own field, rendered into the name                                  | `SO-{customer}-.#####` → `SO-ACME-00001` |
| anything else | Literal text (only a whole part counts as a date token, so `COMM-` stays literal) | `SO-`                                    |

Year, month and day are those of the day it is in the person's time zone, like
the default date of the document.

More examples:

```python
naming = Naming(series="COMP-.#####")  # COMP-00007, never resets
naming = Naming(series="SO-.YYYY.-.#####")  # SO-2026-00042, restarts every year
naming = Naming(series="INV-.YYYY.MM.-.####")  # INV-202603-0117, restarts every month
naming = Naming(series="LOT-{site}-.#####")  # LOT-BERLIN-00001, one sequence per site
```

The counter key is the series with the counter part removed and every date
and field token rendered — that is what makes a yearly or monthly series
restart at 1. Rules:

- Exactly one counter run; an unknown or empty `{field}` is a 400 naming
  the field.
- A bad series fails `erp metadata compile --check` with a clear error, so
  validate before shipping (`uv run erp metadata compile --check`).

## Gap-free mode and the trade-off

- **Default (`gap_free: false`).** The counter is bumped in its own short
  transaction on a dedicated pooled connection, so concurrent creates never
  hold one row lock for the whole request. A request that later rolls back
  still burns its number — gaps are allowed.
- **Gap-free (`gap_free: true`).** The counter is bumped inside the request
  transaction, so a rolled-back document burns no number — at the cost of
  serializing concurrent creates of that series on the counter row.

A save that fails after the number was taken burns it, unless the series is
`gap_free`: after a 409 conflict on the insert or a failing `after_insert`
hook, the next document skips that number. A validation error or a failing
hook before the insert burns none.
Set `gap_free: true` for legally sequential documents (invoices) where
the numbers must have no gaps. The cost is throughput: creates of that
series serialize on the counter row, so use the default everywhere else.
The number is taken after the `before_insert` hooks, right before the insert.
A hook that locks other rows for a new document does so in `lock_sources`, see
"Locks before a new document" in the public page on lifecycle hooks. A request
that creates several documents (bulk create, import) locks all their gap-free
counters before the first one, in the order of their keys. A counter with
`last_value` 0 is one that such a request locked first and took no number from.
The allocation always times out after a few seconds rather than hanging a
request on a contended series row.

## Tenant override

A tenant customizes an entity's series without touching module YAML through
a `naming_override` customization on the entity target:

```json
{ "series": "TENANT-.YY.-.###", "gap_free": true }
```

The override replaces the base rule outright (both series and gap-free flag),
is validated like any series — including `{field}` references, which must
name fields of that entity — and is audited like every other customization
row. The last `naming_override` row written for the target wins, and it
applies only to that tenant.
