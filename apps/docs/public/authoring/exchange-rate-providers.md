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

`fetch` returns one `DayRates` per day, with a `Quote` per currency exactly as
published: "100 JPY = 212.28 HUF" is
`Quote("JPY", 100, "HUF", Decimal("212.28"))`. One side of every quote is the
provider's own currency, the `pivot`. Do not invert or scale anything; the
module does it exactly.

```python
class ExampleBank:
    code: Final = "XBK"
    hosts: Final = frozenset({"rates.example.com"})
    rate_types: Final = frozenset({MID})
    timezone: Final = ZoneInfo("Europe/Vienna")
    published_at: Final = time(14, 15)

    def publishes_on(self, day: date) -> bool:
        return not is_weekend(day)

    def fetch(self, query: RateQuery, send: Send) -> list[DayRates]:
        body = send(Request("https://rates.example.com/daily.xml"))
        return [day for day in _read(body) if query.first <= day.day <= query.last]
```

## Rules

- **Never open a connection.** Call `send(Request(url, headers, body))`, as often
  as needed. It allows HTTPS to `hosts` only, follows no redirects, checks
  certificates and limits time and size. `fetch` runs in a thread, outside any
  database transaction.
- **Read XML with `safe_xml.parse_xml`** (it refuses document types and
  entities) and numbers with `numbers.positive_decimal`. Never use `float`.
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
   network.
4. Add the bank to the [administrator page](../administration/exchange-rates.md)
   with its hosts and publication times.

## Providers that need a key

Services such as Open Exchange Rates or Fixer need an API key, and there is no
approved place to store one yet (issue #93), so none is included. The interface
is ready for them: a request carries its own headers, `fetch` may send one
request per day, and a provider whose pivot is the US dollar works like any
other. What is missing is handing the key to the provider once a credential
store exists.
