---
title: Writing a country pack
sidebar_position: 10
---

A country pack declares regional defaults and offline validation rules.
The kernel owns the contract and the tenant selection; a pack is an
optional module registering itself through the same service registry as
a tax provider. The kernel never names a module, and a minimal build has
no packs and no trace of them.

## The contract

`erp_core.countries` exports `CountryPack`, `CountryDefaults` and the
contract test helper:

```python
from dataclasses import dataclass
from erp_core.countries import CountryDefaults


@dataclass(frozen=True, slots=True)
class CountryDefaults:
    code: str  # ISO 3166-1 alpha-2, uppercase
    name: str
    language: str  # default document language
    locale: str  # CLDR locale (hu-HU, de-AT, …)
    currency: str  # ISO 4217 default
    currency_places: int  # storage scale (HUF keeps 2 minor units)
    display_currency_places: int | None  # None = CLDR's display scale
    date_format: str | None  # only when CLDR needs a country override
    number_format: str | None
    first_weekday: int  # 0 = Monday … 6 = Sunday
    address_format: tuple[str, ...]
    postal_code_pattern: str
    phone_pattern: str
    tax_id_label: str
    tax_id_pattern: str
    tax_id_hint: str
    default_tax_provider: str | None
    fiscal_year_start: tuple[int, int]
```

A pack exposes `code`, `defaults` and three pure validators returning
`bool`: `validate_tax_id`, `validate_postal_code`, `validate_phone`.
There is no network lookup (no VIES/NAV call) and no write path.

## Registering

```python
from erp_core.countries import (
    CountryPack,
    country_pack_feature,
    country_pack_service_name,
)


class HungaryTaxModule(Module):
    name = "tax_hu"

    def register(self, ctx):
        ctx.features.provide(country_pack_feature("HU"))
        ctx.services.provide(
            country_pack_service_name("HU"),
            HungaryCountryPack(),
            protocol=CountryPack,
        )
```

Declare the feature in `module.yaml`:

```yaml
provides:
  features: [tax.provider.hu, country.pack.hu]
```

Availability is tenant-gated through the matching feature, exactly like a
tax provider. `GET /api/v1/countries` lists every registered pack with
the tenant verdict; `GET /api/v1/countries/{code}` returns one.

## Selecting a country

The kernel `core.Company` entity carries **Country**, **Language** and
**Currency**. The country selects the pack; blank language and currency
fields are filled from its defaults, while explicit values always win.
New documents inherit the pack's currency and tax country only when the
client omitted them, so a Hungarian company creates HUF invoices by
default and a clerk can still bill in EUR.

## Testing a pack

```python
from erp_core.countries import assert_country_pack_contract

pack = assert_country_pack_contract(HungaryCountryPack())
```

The helper checks code shapes, a supported language and locale, currency
and place bounds, first weekday, compilable patterns, the fiscal-year
start and deterministic validators. Add tables for every valid and
invalid tax-id form (the Hungarian adószám checksum, VAT form and county
code), postal codes and phones, plus a registration test proving the
feature and service are provided.

Hungary is the first implementation: HUF with no fillér in display but
two stored minor units, Monday-first weeks, four-digit postal codes,
`+36`/`06` phone forms, the `12345674-1-42` / `HU12345674` adószám forms,
`hu` as the default language and the `hu` tax provider suggestion.

## What stays out of the kernel

The kernel never imports a pack, names its module or puts pack strings in
a contract test. A missing pack simply means no defaults are filled;
`GET /api/v1/countries` returns an empty list on a minimal build. Country
packs that need a chart of accounts or e-invoicing add those as their own
modules and features.
