---
title: Master data
sidebar_position: 2
---

Currencies, exchange rates, units of measure and countries live in the
**Master data** module (`masterdata`, always installed with the standard
build). Every tenant gets the same reference tables; sales, inventory and
accounting read them instead of keeping their own copies. When enabled, a
**Master data** section appears in the sidebar with Currencies, Currency
Rates, Units of Measure, UOM Conversions and Countries.

Record names are assigned automatically (`CURR-00001`, `FX-2026-00001`,
`UOM-00001`, `UOMC-00001`, `CTRY-00001`, and so on).

## Currencies

| Field          | Meaning                                                                        |
| -------------- | ------------------------------------------------------------------------------ |
| Code           | ISO 4217 code (`USD`, `EUR`, `JPY`). Stored uppercase; the business key.       |
| Currency name  | `US Dollar`.                                                                   |
| Symbol         | `$`, `€`, `¥` — empty where no single standard sign exists.                    |
| Decimal places | ISO minor units (`2` for USD, `0` for JPY, `3` for BHD).                       |
| Rounding rule  | `half_up` (default), `half_even`, `up` (away from zero), `down` (toward zero). |
| Active         | Inactive currencies stay in history but are hidden from pickers.               |

The installation ships every active ISO 4217 currency with its ISO minor
units, so a new tenant starts with USD, EUR, JPY and 160 others ready.
Tenants can add rows (for example supranational units) but never have to.

## Currency Rates

One quote per currency pair and day: how many **to** units one **from**
unit buys on **rate date**, plus where the quote came from (**source**,
for example `ECB`). A pair has one quote per day; to correct one, change it, and
its history keeps the old value.

A document uses the newest quote on or before its date. You only store the
direction you receive: a USD → EUR quote also answers EUR → USD with its
inverse. When both directions have quotes:

- the newer one counts;
- on the same day, a quote a person entered goes before an automatic one, and
  then the direction asked for;
- between two **automatic** quotes only: a newer one in the opposite direction
  does not replace one in the direction asked for that is at most a week old.
  Banks close on different days: on a Hungarian holiday, euros into forints
  stay at the last forint rate instead of switching to another bank's rate for
  the day. A quote a person entered counts until any newer one arrives.

The optional [Exchange Rates](../administration/exchange-rates.md) module fills
this table every business day from a central bank. It never changes a rate you
entered; a correction by the bank replaces the automatic rate of that day in
place, and the history of the rate keeps the old value.

## Units of measure

| Field     | Meaning                                                     |
| --------- | ----------------------------------------------------------- |
| Unit name | `Kilogram`.                                                 |
| Symbol    | `kg` — the business key. Case matters (`m` is not `M`).     |
| Category  | `Count`, `Mass`, `Volume`, `Length` or `Time`.              |
| Active    | Inactive units stay in history but are hidden from pickers. |

The installation ships a standard set — unit, piece, dozen, kg, g,
tonne, litre, millilitre, metre, centimetre, kilometre, hour, day —
with their conversions (dozen ↔ piece, kg ↔ g ↔ tonne, l ↔ ml,
m ↔ cm, km ↔ m, day ↔ hour).

## UOM Conversions

One direction per pair: **factor** multiplies a **from** quantity into
**to**. Conversion derives the inverse and chains within a category
(tonnes → grams runs through kilograms), but never crosses categories —
converting kilograms to metres is a data error and is refused both in
the form and in the conversion service.

## Countries

ISO 3166-1 countries with alpha-2 and alpha-3 codes, the ISO numeric
code, the international calling code, the common short name, and the
default currency. The installation ships all 249 countries with their
default currencies linked (Germany → EUR, Japan → JPY, Antarctica →
none).

## What you can do

- **List** every table: search by code, name or symbol, filter by active
  or category, sort any standard column, page through 20 at a time.
- **Create** currencies, rates, units, conversions and countries with
  the list's **New** button. Codes normalize to uppercase on save
  (`usd` becomes `USD`); a conversion whose units live in different
  categories is rejected with a field error.
- **Add custom fields** (Tenant Admin) with Customize, exactly as
  described in [Custom fields](../administration/custom-fields.md).

## Who can do what

- **Tenant Admin**, **Administrator**, **System Manager** — everything
  on all five tables.
- **All** — read. Every system user reads master data; only the admin
  roles change it.

## For module developers

Other modules link to `masterdata.Currency`, `masterdata.Uom` and
`masterdata.Country` through ordinary `link` fields, and call the
`masterdata.currency` / `masterdata.uom` registry services
(`ARCHITECTURE.md` §10.7) instead of reimplementing money or
conversion math:

```python
from erp_core.services import UnknownServiceError
from erp_masterdata.money import CURRENCY_SERVICE

try:
    currency = registries.services.get(CURRENCY_SERVICE)
except UnknownServiceError:
    currency = None  # masterdata not in this build: skip currency logic

if currency is not None:
    total = await currency.convert(
        connection,
        tenant_id=tenant_id,
        amount=amount,
        from_currency=order.currency_id,
        to_currency=base.id,
        on_date=order.posting_date,
    )
```

Depending on master data is optional by design. Masterdata provides two
features, `masterdata.currency` and `masterdata.uom`; declare the ones you
use in `module.yaml` (see [Feature dependencies](/authoring/features)):

```yaml
optional_depends: [masterdata >=0.1]
uses:
  - feature: masterdata.currency
    fallback: skip
    reason: Convert totals to the company currency
```

Then ask at run time with `await ctx.features.available("masterdata.currency")`
or fetch the service with `ctx.services.optional("masterdata.currency")`
(`None` when masterdata is absent); `erp build` lists the degradation when
a build leaves masterdata out.

- Declare `optional_depends: [masterdata >=0.1]` in `module.yaml` so the
  loader orders masterdata first when it is present — and never `depends`,
  or a build without masterdata fails.
- Always degrade: catch `UnknownServiceError` (service absent) and the
  `MasterdataError` failures (`MissingRateError`, `MissingConversionError`,
  `UomCategoryError`, `UnknownCurrencyError`, `UnknownUomError`), and
  hide or skip the feature instead of failing the request. See
  [Optional modules](optional-modules.md) for the rules.
- A module that brings rates in uses the service too: `currency_ids`,
  `stored_rates`, `new_rate` and `save_rates`. A new rate names the row it
  replaces, and `save_rates` leaves it out when somebody changed that row
  meanwhile. Rates written this way count as automatic.
- Money stays `Decimal`: `round_currency(amount, decimal_places,
rounding)` for per-currency rounding, `convert_currency(...)` for the
  rate-table lookup, `convert_uom(...)` for chained unit conversion.
- In tests, seed a tenant with `ensure_fixtures(connection, tenant_id)`
  (idempotent) instead of hand-writing ISO rows.
