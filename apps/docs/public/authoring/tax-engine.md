---
title: Writing a tax country pack
sidebar_position: 9
---

The kernel owns the tax interface and a built-in fallback; country packs
are optional modules that plug a provider into it. The pack never
imports invoicing or the kernel's documents, and invoicing never names a
pack. This page describes the provider contract, the data and the
guarantees the engine gives a pack.

## The interface

`erp_core.tax` exports the protocol and plain data types:

```python
from erp_core.tax import (
    TaxProvider,
    TaxContext,
    TaxLineInput,
    TaxLineResult,
    TaxBreakdown,
    build_breakdown,
)


class HungarianTaxProvider:
    code = "hu"

    async def calculate(
        self, context: TaxContext, lines: Sequence[TaxLineInput]
    ) -> TaxBreakdown: ...
```

`TaxContext` carries the tenant, transaction kind (`sale`/`purchase`),
document date, currency and decimal places, the currency rounding rule,
the seller/buyer countries, the party tax number and status, the
`language` of the document and an optional request `connection`. Write an
`exemption_reason` in that language: it is stored with the document and
printed on it as it is. The connection is the only I/O hook: a
pack may read its own rate and settings rows through it. `calculate`
itself never writes and must be deterministic for the same stored data.

`TaxLineInput` carries the already-rounded line net amount, the optional
explicit line rate, the category code and the item name. Return one
`TaxLineResult` per input line, then group them with the kernel helper:

```python
return build_breakdown(self.code, results, context)
```

The helper builds the `TaxTotal` rows, sorts them deterministically and
sums the charged line taxes into `TaxBreakdown.tax_total`; a pack must not
hand-build that shape. Keep the percentage unquantized (7.545% stays
7.545%); only the taxable base and the resulting tax are money and use the
currency's places. `charged` says whether the tax enters the document
total (reverse charge sets it false); `account_role` is `output` on sales
and `input` on purchases.

The kernel validates every result before a document stores it:

- one result per input line, unique indices, finite `Decimal` values;
- the taxable base equals the input net amount and the tax equals
  `round(base × rate / 100)` on the context's places and rounding rule;
- `TaxTotal` entries are exactly the grouping of the line results;
- `tax_total` equals the sum of the charged lines.

A provider that raises, returns a different shape or returns an
inconsistent breakdown is refused with a field error. Nothing is stored
and nothing posts.

## Registering a provider

Register the service and its matching feature in the module's
`register` hook. The feature id is what tenant-gates the provider, so it
must exist even when the pack has no other capabilities:

```python
from erp_core.tax import TaxProvider, provider_service_name


class HungaryTaxModule(Module):
    name = "tax_hu"

    def register(self, ctx):
        ctx.features.provide("tax.provider.hu")
        ctx.services.provide(
            provider_service_name("hu"),
            HungarianTaxProvider(),
            protocol=TaxProvider,
        )
```

Declare both in `module.yaml`:

```yaml
provides:
  features: [tax.provider.hu]
uses:
  - feature: tax.engine
    fallback: skip
    reason: Register a provider through the kernel tax engine
```

The tenant selects the code (`hu`) in the kernel `core.TaxSettings`
singleton. The settings form gets its choices from the kernel provider
catalog (`GET /api/v1/tax/providers`), so a second pack needs no frontend
change. The kernel validates the selected code at save time through its
own document-validation path, not the module hook registry: a minimal
build still registers zero module-style hooks. The engine
resolves `tax.provider.hu`, checks that the feature is available for the
tenant, and only then calls the provider. Without a selection it uses the
built-in `simple` provider, which reproduces the pre-engine percentage
behaviour exactly. An unknown or disabled code is refused, never silently
replaced (a pack disabled after selection fails with a message naming Tax
Settings).

## Rates are data, not code

Store rates and categories in the module's own schema with validity
dates. The Hungary pack uses:

- a `TaxCategory` (code, treatment, exemption reason, active) and a
  `TaxRate` (code, category, percentage, valid from/to, active, seeded);
- a per-tenant settings singleton for the default category, the
  line-override policy and the output/input VAT accounts.

A rate change closes the old row and inserts a new one. Overlapping
validity windows for one category are refused with a field error, and
seeded rows are read-only except for closing their `valid_to`. The
provider picks the row whose `valid_from` is on or before the document
date and whose `valid_to` is empty or on/after it. A submitted document
keeps its stored tax rows, so history is never recalculated.

Give a rate its range in `checks` (`rate >= 0 AND rate <= 100`); the platform
refuses NaN and Infinity in every numeric field. Use composite `(tenant_id, x)` foreign keys, scope every query by
`tenant_id`, keep client roles without grants, and seed tenant
rows from `on_install` idempotently. Add a module migration, never a
platform migration.

## Rounding and reverse charge

Round per line on the context's currency places and rule; the kernel
does not re-round a valid result. Keep the rate unquantized and quantize
only the base and tax amounts. Per-document rounding is not the default:
a pack that needs it must still return line results whose tax matches
the line formula, so document-level schemes belong behind the same
per-line contract or a later engine extension.

Reverse charge stores the self-assessed tax on the line but sets
`charged=False`. The posting path debits input VAT and credits output
VAT for a purchase and leaves the supplier total unchanged; a sales
reverse-charge line records the reason without posting either side.
A purchase from another EU member with a tax number defaults to reverse
charge (acquisition); a sale defaults to intra-EU. Exempt, intra-EU and
export lines carry a stored exemption reason.

## Testing a pack

Call the shared contract helper in the pack's own tests:

```python
from erp_core.tax import assert_provider_contract

result = await assert_provider_contract(
    HungarianTaxProvider(),
    context=context_with_request_connection,
    lines=[TaxLineInput(net_amount=Decimal("1000"), tax_category="standard")],
)
```

It runs the provider twice, proves determinism and validates the
breakdown with the same kernel rules the document path uses. Add tests
for every rate and category, the validity boundary, unknown categories,
rounding places, reverse charge, a disabled override policy and tenant
isolation. A pack that only tests its own `calculate` misses the
contract the engine actually enforces.

## What the kernel guarantees

- One provider per tenant, selected by settings; the built-in simple
  provider always works, even in a minimal build.
- No document module imports a pack, and no pack imports a document
  module. The seam is the service name plus the feature id.
- A validated `TaxBreakdown` is safe to store and post: the document
  and the ledger use the same rows.
- Tax rows are immutable once the document submits; rate changes never
  rewrite history.
- A missing, disabled or failing provider refuses the document with a
  clear field error before any write or posting.
