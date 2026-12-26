---
title: "Exchange rate providers"
sidebar_position: 14
---

The `exchange_rates` module (see
[Exchange rates](../administration/exchange-rates.md)) asks a **provider** for
published rates and does everything else itself: the schedule, inversion and
cross rates, storage, the log and the care for rates people entered. Adding a
bank means describing how to ask it and how to read its answer.

Providers are part of the module, because each one is an address the server
calls. Add yours to `modules/exchange_rates`.

## The interface

`erp_exchange_rates.providers.base.Provider`:

| Member               | Meaning                                                                                                    |
| -------------------- | ---------------------------------------------------------------------------------------------------------- |
| `code`               | Short name, stored with every rate                                                                         |
| `hosts`              | The only hosts its requests may go to                                                                      |
| `rate_types`         | What it really publishes, out of `Mid`, `Buy` and `Sell`                                                   |
| `timezone`           | Where the publication time and days are counted                                                            |
| `published_at`       | Local time by which the rates of the day are out, with a small margin                                      |
| `publishes_on(day)`  | Whether rates are expected for a day (weekends, holidays; helpers in `calendars.py`)                       |
| `fetch(query, send)` | The published days of `query.first` to `query.last` for `query.rate_type`; days without rates are left out |

`fetch` returns one `DayRates(day, pivot, quotes)` per day:

- `pivot` is the provider's own currency: EUR for the ECB, HUF for the MNB.
- `quotes` maps the code of the **other** currency to its `Quote`, exactly as
  published: "100 JPY = 212.28 HUF" is
  `"JPY": Quote("JPY", 100, "HUF", Decimal("212.28"))`, and "1 EUR = 1.0695 USD"
  is `"USD": Quote("EUR", 1, "USD", Decimal("1.0695"))`.
- Leave the pivot itself out, also when the bank lists it as "1".

Do not invert or scale anything; the module does it exactly.

```python
"""Example Bank: euro rates of the day."""

from __future__ import annotations

import re
from datetime import date, time
from typing import Final
from zoneinfo import ZoneInfo

from erp_exchange_rates.calendars import is_weekend
from erp_exchange_rates.providers.base import (
    MID,
    UNEXPECTED_ANSWER,
    DayRates,
    ProviderError,
    Quote,
    RateQuery,
    Request,
    Send,
)
from erp_exchange_rates.providers.numbers import positive_decimal
from erp_exchange_rates.safe_xml import UnsafeXmlError, parse_xml


class ExampleBank:
    """Reads `<rates day="2026-12-23"><rate code="USD" value="1.0695"/></rates>`."""

    code: Final = "XBK"
    hosts: Final = frozenset({"rates.example.com"})
    rate_types: Final = frozenset({MID})
    timezone: Final = ZoneInfo("Europe/Vienna")
    published_at: Final = time(14, 15)

    def publishes_on(self, day: date) -> bool:
        """Every weekday."""
        return not is_weekend(day)

    def fetch(self, query: RateQuery, send: Send) -> list[DayRates]:
        """The rates of the day, when it is in the period of ``query``."""
        body = send(Request("https://rates.example.com/daily.xml"))
        try:
            (_, header), *rates = parse_xml(body)
            day = date.fromisoformat(header["day"])
            quotes = {
                rate["code"]: Quote(
                    "EUR", 1, rate["code"], positive_decimal(rate["value"], where=rate["code"])
                )
                for _, rate in rates
                if re.fullmatch("[A-Z]{3}", rate["code"])
            }
        except (UnsafeXmlError, KeyError, ValueError) as exc:
            raise ProviderError(UNEXPECTED_ANSWER, f"cannot read the file: {exc}") from exc
        return [DayRates(day, "EUR", quotes)] if query.first <= day <= query.last else []
```

`parse_xml(body)` returns every element in document order as a pair of its name
(without the namespace) and its attributes. `positive_decimal(text, where=...)`
accepts digits with an optional decimal point; `where` names the value in the
error message.

## Rules

- **Never open a connection.** Call `send(Request(url, headers, body))`, as often
  as needed. It allows HTTPS to `hosts` only, follows no redirects, checks
  certificates and limits time and size. `fetch` runs in a thread, outside any
  database transaction.
- **Read XML with `parse_xml`** (it refuses document types and entities) and
  numbers with `positive_decimal`. Never use `float`.
- **Refuse what you do not recognise.** Raise
  `ProviderError(UNEXPECTED_ANSWER, "what was wrong")`. A missing rate is a
  warning, a wrong one is a wrong ledger. A period without rates is an empty
  list, not an error.
- **Check that columns and labels belong together** where the format allows it.
  Swapped columns look right cell by cell. As a last net the module holds back
  rates that moved more than 20 percent.
- **Keep `details` free of secrets**: administrators see them in the log.

## Steps

1. Write the class in `providers/` and add it to `PROVIDERS`.
2. Add the code to the `provider` choices of the three entities, translate it in
   every catalog, and run `uv run erp db revision exchange_rates -m add_<code>`.
3. Record a small real answer in `tests/fixtures/` and test against it: the
   values, a period without rates, and changed pages. Tests never use the
   network. Add the host to `test_providers_call_the_banks_only`: the list there
   is the reviewed set of addresses the server may call.
4. Add the bank to the [administrator page](../administration/exchange-rates.md)
   with its hosts and publication times.

## Providers that need a key

Services such as Open Exchange Rates or Fixer need an API key, and there is no
approved place to store one yet (issue #93), so none is included. The interface
does not support keys today. Before such a provider can be added:

- `fetch` has to receive the credentials; a provider is one object for the whole
  process and must not keep them;
- answers must not be shared between tenants. `RateFeed` shares every answer by
  provider and period, which is right for public files and wrong for something
  one tenant pays for.
