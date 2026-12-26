---
title: Writing a country pack
sidebar_position: 10
---

A country pack declares regional defaults and an offline tax-id validator.
The kernel owns the contract and the tenant selection; a pack is an
optional module registering itself through the same service registry as a
tax provider. The kernel never names a module, and a minimal build has no
packs and no trace of them.

## The contract (what is consumed today)

`erp_core.countries` exports `CountryPack`, `CountryDefaults` and the
contract test helper. The contract deliberately contains only fields the
platform consumes:

```python
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CountryDefaults:
    code: str  # ISO 3166-1 alpha-2, uppercase
    name: str  # English display name
    language: str  # default Company/document language
    locale: str  # CLDR locale (hu-HU, de-AT, …)
    currency: str  # ISO 4217 default
    tax_id_label: str  # "Adószám"
    tax_id_pattern: str  # published regex, including the HU prefix
    tax_id_hint: str  # example shown by the web tax-number field
    default_tax_provider: str | None  # suggested tax.provider.<code>
```

A pack exposes `code`, `defaults` and one pure validator returning `bool`:
`validate_tax_id`. There is no network lookup (no VIES/NAV call) and no
write path. Postal-code and phone helpers may live in the pack module as
private country rules, but they are not part of the kernel contract.

Consumption today:

| Field                                           | Consumer                                                                     |
| ----------------------------------------------- | ---------------------------------------------------------------------------- |
| `language`                                      | Company blanks are filled from the pack; new documents/print fall back to it |
| `currency`                                      | Company blanks and omitted invoice currency (after tenant Invoice Settings)  |
| `tax_id_label`, `tax_id_pattern`, `tax_id_hint` | Invoice party tax-number validation and the web hint/label                   |
| `default_tax_provider`                          | Suggested while Tax Settings stores no explicit provider (feature-gated)     |
| `code`, `name`, `locale`                        | Catalog listing, selection and validation                                    |

Date/number formats come from CLDR (Babel/Intl), first weekday from CLDR,
and fiscal-year/address rules live in their owning modules until a kernel
consumer exists. They are not part of this contract.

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
the tenant verdict; `GET /api/v1/countries/{code}` returns one. The web
Company country picker lists every ISO 3166-1 country with the available
packs first and flagged, and falls back to free text when no pack exists.
The API's `defaults.name` is the pack's source-language name; the picker
localizes the ISO code itself with `Intl.DisplayNames`. The invoice
tax-number hint reads the same catalog.

## Selecting a country

The kernel `core.Company` entity carries **Country**, **Language** and
**Currency**. Blank values normalize to NULL and are filled from the
enabled pack; explicit values always win. A regional language such as
`hu-HU` normalizes to its base (`hu`). New documents inherit the pack's
currency and tax country only when the client omitted or blanked them.
Precedence for the default document currency is:

1. the explicit request value,
2. the tenant's explicit `InvoiceSettings.base_currency` value,
3. the company's **Currency**,
4. the country pack's `currency`.

The lazy Invoice Settings row stores "no explicit base choice" as empty,
so creating it does not change the effective base. The company's or the pack's
currency is also used as the ledger base when no explicit choice exists, and
the first posting then fixes it; it is not treated as a foreign currency against a phantom USD default.

So a HU company with a USD ledger gets USD documents (and no spurious
missing-rate error); a HU company without Invoice Settings gets HUF.

## Money display rule

The kernel has one CLDR display-scale table (`HUF` displays without
fillér). Display never hides stored value: whole amounts use the display
scale (`302 Ft`), fractional amounts use the currency's full storage scale
(`301,50 Ft`, `0,40 Ft`). Web `Intl`, kernel Babel and print templates all
apply that rule; print sandbox filters call `erp_core.i18n.formats`.

## Testing a pack

```python
from erp_core.countries import assert_country_pack_contract

pack = assert_country_pack_contract(HungaryCountryPack())
```

The helper checks code/service shape, a supported language, a parseable
CLDR locale, ISO currency, non-empty labels, the tax-id pattern, the
suggested provider shape, callable/deterministic boolean validation, and
rejects code mismatches. Add tables for every valid and invalid tax-id form
(the Hungarian adószám checksum, VAT form and county code), plus a
registration test proving the feature and service are provided.

Hungary is the first implementation: `hu` language, HUF default, the
`10773381-2-44` / `HU10773381` adószám forms (checksum
`(10 - sum % 10) % 10`, county codes 02-20, 22-44 and 51), four-digit postal
codes and `+36`/`06` phone forms in the pack module, and the `hu` tax
provider suggestion.

## What stays out of the kernel

The kernel never imports a pack, names its module or registers pack rules
in the module hook registry. A missing or disabled pack simply means no
defaults are filled; `GET /api/v1/countries` returns no available pack on a
minimal build. Country packs that need a chart of accounts or e-invoicing
add those as their own modules and features.
