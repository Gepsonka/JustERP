---
title: Exchange rates
sidebar_position: 19
---

The optional **Exchange Rates** module (`exchange_rates`, part of the
standard build) brings in currency rates from a central bank every business
day. It writes them into **Master data → Currency Rate**, the table invoices,
payments and accounting already use, so nothing else changes. Without the
module, or while it is switched off, you enter rates by hand as before.

## Turn it on

Enable **Exchange Rates** in the Apps catalog (switch off **Apps only** to see
it: it is a helper module, not an app). Every company gets an entry
under **Master data → Automatic Rates**, switched off: nothing is fetched until
you turn it on. A new company gets its entry when you create it.

Open the entry of a company and set:

| Field                         | Meaning                                                                                                                                                                 |
| ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Fetch rates automatically** | On or off. Turning it on starts the first fetch right away.                                                                                                             |
| **Provider**                  | The European Central Bank (ECB) or the Hungarian National Bank (MNB). A company in forints starts with the MNB, every other one with the ECB. Neither needs an account. |
| **Rate type**                 | Mid: the only type the ECB and the MNB publish.                                                                                                                         |
| **Base currency**             | The currency rates are stored into. Leave it blank to use the currency of the company, or of its country.                                                               |

Use the currency your ledger is kept in as the base currency. When the
**Base currency** in Invoice Settings differs from the currency of the company,
set the same one here.

Companies share the currency rates of the tenant. Two companies with the same
base currency therefore need the same provider and rate type; the second one is
refused otherwise. Companies with different base currencies are independent.
When you change the currency of a company to one another company already
supplies, that company goes on and the changed one shows "Settings of another
company conflict" until both agree.

## What is fetched, and when

The rates of every active currency that the bank publishes are stored as
"currency → base currency". The fetch log lists the active currencies the bank
does not publish; enter those by hand. A currency you activate later gets its
rates within minutes.

| Provider | Published                          | Fetched from about | Not published on                                                           |
| -------- | ---------------------------------- | ------------------ | -------------------------------------------------------------------------- |
| ECB      | around 16:00 Central European Time | 16:20              | weekends, 1 January, Good Friday, Easter Monday, 1 May, 25 and 26 December |
| MNB      | around 11:00 Budapest time         | 11:20              | weekends and Hungarian public holidays (24 December included)              |

The times follow summer time. A normal day needs one request. On weekends and
holidays nothing is requested, and the last rates stay in use.

Each fetch reads the last two weeks again, or everything since the last stored
day after a longer gap (up to 90 days). A rate the bank corrected or
published late is taken over with the next fetch; **Rate Fetch** counts it
under **Rates corrected** and the history of the currency rate shows the old
value. **Documents that are already posted keep the rate they were posted
with.** A draft keeps its rate too, until its date or currency changes.

### Inverted and cross rates

A bank quotes against its own currency: the ECB in euros, the MNB in forints.
For another base currency the rate is calculated from the published numbers:

- **inverted**: 1 EUR = 1.0695 USD gives USD → EUR 0.935016362786;
- **cross rate**: 1 EUR = 365.58 HUF and 1 EUR = 1.0695 USD give HUF → USD
  0.002925488265.

The calculation is exact and rounded once, at the end, half up to 12 decimals.
Rates quoted for 100 or 1000 units are stored for one unit.

## Where a rate came from

**Currency Rate** names the source of each rate, for example `MNB (Mid)`.
**Master data → Rate Origin** has the details: the numbers as the bank
published them, how the rate was calculated, when it was fetched and by which
fetch. Everyone who can read currency rates can read the origins.

## Your own rates

A rate you enter or change yourself always wins and is never overwritten, not
even by a correction of the bank.

- Enter it before or after the fetch, or change an automatic rate. Its source
  becomes `Manual` unless you name one, and Rate Origin marks the replaced rate.
- You may enter it in either direction. When EUR → HUF is fetched and you enter
  HUF → EUR for a day, yours is used for that day.
- It counts until a newer rate arrives, whichever way round either is stored.
  Enter EUR → HUF 400 for a Friday: it is used that day and over the weekend, for
  euros into forints and back. When the bank publishes Monday's rate, documents
  from Monday on use that one. For a fixed rate, say for a whole month, turn the
  automatic rates of the company off and enter it on the first day.
- To go back to the rate of the bank, delete yours. A rate you entered the other
  way round leaves nothing behind. Where you had changed the automatic rate
  itself, the module fetches it again: within the hour for the newest day, with
  the next fetch for the last two weeks.

[Master data](../modules/masterdata.md#currency-rates) has the exact rule for
which rate a document uses.

## When rates are missing

The last known rates stay in use, and **Automatic Rates** shows a warning:

| Status                                                  | Meaning                                                                                      |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Up to date                                              | The newest rates the bank should have published are stored.                                  |
| Waiting for the bank                                    | The rates of the day are not out yet.                                                        |
| Outdated: last known rates in use                       | They are still missing after three tries. It may be a holiday the bank added.                |
| Fetch failed: last known rates in use                   | The bank could not be reached or sent something unexpected; see **Problem**.                 |
| Incomplete: last known rates in use for some currencies | Some currencies need a look; **Currencies concerned** lists them. The others are up to date. |

**Latest rates** is the day of the rates in use, **Rates expected for** the day
that is missing. The module tries again every hour, after six tries every six
hours, until the rates arrive.

**Master data → Rate Fetch** is the log: one entry per company and day with
the number of attempts, the problem, technical details and the time of the next
attempt. After the third failed try, every **Tenant Admin** gets a message in
the inbox when the [Notifications](notifications.md) module is enabled. Without
it, the status and the log still tell.

| Problem                                     | What to do                                                                                                                                                                                                            |
| ------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The bank cannot be reached                  | Usually passes. If it does not, check that the worker may open HTTPS connections to the bank (below).                                                                                                                 |
| The bank refused the request                | The bank answered with an error. If it lasts, its address may have changed: update JustERP.                                                                                                                           |
| The bank sent an unexpected answer          | The format changed. No rate was stored. Enter rates by hand and report it.                                                                                                                                            |
| The bank does not publish the base currency | Choose another provider or base currency.                                                                                                                                                                             |
| The company has no active base currency     | Set the currency of the company, or activate it in **Master data → Currency**.                                                                                                                                        |
| Settings of another company conflict        | Give both companies the same provider and rate type.                                                                                                                                                                  |
| The bank left out some currencies           | The bank published no rate for a currency it usually has. The module keeps asking. If the bank gave the currency up, the warning ends after two weeks and the currency moves to **Active currencies without a rate**. |
| Rates held back: unusually large change     | See below.                                                                                                                                                                                                            |
| Rates were being changed at the same time   | An import, for example, held the rates the fetch needed. It tries again by itself.                                                                                                                                    |

### Rates that moved too far

A rate that moved more than 20 percent against the last one is not stored: it
is more likely a mistake on the page of the bank than a market. The other
currencies are stored as usual, and the last known rate stays in use. The fetch
log shows both numbers under **Technical details**.

Compare them with the website of the bank. When the rate is right, create a new
entry in **Rate Fetch** and tick **Accept large changes**. When it is wrong,
enter your own rate for that day; the warning goes away. The first rate of a
currency is compared with the last one you entered yourself, if there is one.

## Fetch now

Create a new entry in **Rate Fetch** and choose the company. The worker
fetches within seconds and fills in the result; reload the entry to see it. One
fetch per company can wait at a time, and automatic rates must be turned on. An
answer from the last minute is used again instead of asking the bank twice.

## Permissions

| Role                                        | Automatic Rates | Rate Fetch      | Rate Origin |
| ------------------------------------------- | --------------- | --------------- | ----------- |
| Tenant Admin, Administrator, System Manager | read, change    | read, fetch now | read        |
| Accounts Manager                            | read            | read            | read        |
| All                                         | none            | none            | read        |

Choosing a company needs the right to read companies. A role you create for
this job needs that right as well.

## For operators

The worker makes the requests, never the API and never a browser. It opens
HTTPS connections on port 443 to these hosts only:

- `www.ecb.europa.eu`
- `www.mnb.hu`

Allow both if you restrict outgoing traffic; proxy settings are not read. The
requests carry no information about your installation. Tenants share an answer
for five minutes, so many tenants do not mean many requests.
