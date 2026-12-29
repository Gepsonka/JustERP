---
title: Payments
sidebar_position: 6
---

The Payments module (`payments`, version 0.2.0) records money moving in
and out and closes the loop with invoicing: a **Payment Entry** settles
Sales or Purchase Invoices, moves their outstanding amount, and posts a
balanced voucher to the general ledger. **Bank statements** can be
imported and reconciled against payments in a two-pane matching screen.

It is an optional module that hard-depends on Accounting and Invoicing.
The `accounting` distribution includes it.

## Payment entries

A payment has a direction, a party, a posting date, the bank or cash
chart account that holds the money, an amount, a currency and an
exchange rate (resolved from Currency Rate when left empty). A
**Receive** payment is money from a customer; a **Pay** payment is money
to a supplier. The amount and every allocation must fit the payment
currency's own decimal places (JPY 0, USD 2, KWD 3); the server refuses
extra places with a field error instead of rounding silently.

When a foreign invoice is paid at a different rate, the base difference
posts to the **Exchange gain/loss account** in Payment Settings; the
invoice's control account returns to zero when it is fully paid.

The **Allocations** child table names the invoices the payment settles:
each row carries the invoice type, the invoice, and the amount to apply.
Allocated amounts are capped by both the payment amount and the
invoice's outstanding amount. Anything not allocated is an **advance**:
it posts to the advance/clearing account in Payment Settings and leaves
the invoice untouched.

Submit a payment to post it and freeze it; cancel it to append the
reversing entries and restore the invoices' outstanding amounts. Draft
payments are editable by their owner (or a Payments Manager).

### Register a payment from an invoice

Open a submitted Sales or Purchase Invoice and choose **Register
payment**. The dialog defaults the amount to the outstanding balance,
asks for the date, payment account and reference, then creates and
submits the payment. An amount above the outstanding balance becomes an
advance.

### Print a receipt

With [Printing](./printing.md) enabled, a payment prints with the format **Payment
Receipt**: who paid, the date and reference, the invoices it pays, the amount, and
what of it is not used for an invoice yet. A payment you made prints as a payment
voucher.

### Invoice statuses

Submitted invoices move with their payments: `Unpaid` (nothing paid),
`Partially Paid` (some outstanding), `Paid` (zero outstanding). The
outstanding amount is server-maintained and read-only. Cancelling an
invoice is refused while payments are allocated to it; cancel those
payments first.

## Bank statements

Create a **Bank Account** that links the real account to its chart
account, then import a CSV into a **Bank Statement**. The importer asks
for the CSV column that holds each canonical field:

| Field         | Required | Notes                                         |
| ------------- | -------- | --------------------------------------------- |
| `date`        | yes      | in the order that you choose                  |
| `description` | yes      | free text                                     |
| `amount`      | yes      | signed: deposit positive, withdrawal negative |
| `reference`   | no       | cheque/transfer reference                     |

Re-importing the same file is idempotent even with different line
endings: the hash is normalized. Line fingerprints are per bank account,
not per statement, so a re-export with overlapping dates skips the
transactions already imported instead of duplicating them. Each import
is limited to 1,000 rows and 2 MB; larger files are refused with a clear
error. The parser is a module-local seam, so MT940/CAMT.053/OFX can be
added later without changing the matching tables. Manual statement lines
can also be created through the generic API.

How the file **writes numbers** (`1234,56` or `1234.56`) and **dates** (year, day
or month first) is taken from the file, if a value in it can be read in one way
only, such as `5,00` or `31.12.2026`. If the file leaves it open, as `03.04.2026`
does, nothing is imported, and the dialog asks you to choose. A value that does
not fit refuses the whole file and names the row, so no amount or date is ever
read as another one. The rules are those of
[every import](./import-export.md#how-numbers-and-dates-are-read), but an amount
with a currency is refused. Commas, semicolons and tabs between the cells are
recognized. The dialog also takes an optional opening balance and the bank's
closing balance, written as in your language.

Over the API these are `decimal_sign` and `date_order`. If you leave them out, the
same rule applies.

If a date or an amount could also have been read as another one, the dialog shows
after the import what became of the first of them: “03.04.2026” in row 2 was read as
March 4, 2026. Look at it, because one mistyped `04.13.2026` makes the month come
first in the whole file. Over the API it is `read_as`.

In a file with commas between the cells, an amount such as `1234,56` needs quotes
around it. Without them it is two cells. If the column behind the amounts has only
one or two digits in every row that has something there, the file is refused:
the importer can't know whether they are the decimals. Put the quotes in, or choose
the decimal point if they are values of their own.

### Correcting a statement

Importing the same file again changes nothing, and the dialog says so (`created`
is `false` over the API). To correct a statement that was read in the wrong way:

1. Import the file again with the right settings.
2. The dialog says that the file was imported before. Choose **Replace statement**
   and confirm.

The statement is deleted with all of its lines, also those that were entered by
hand, and the file takes its place under a new number. If the file is refused, the
old statement stays.

**Delete statement** on the reconciliation page or on the statement's own page
deletes it with its lines, for example when the file went into the wrong bank
account. Both need the right to delete statements and statement lines, which Tenant
Admin, Payments Manager and Bank Reconciliation have.

A statement stays as long as one of its lines has a payment. Undo the match first.
If the payment was created from the line, cancel it too, or delete its draft. The
same goes for deleting a single line.

A payment remembers which row of the file it was created from, also when the
statement is deleted and imported again. So the row can't be paid a second time, and
a cancelled payment can be amended as long as nothing else pays its line: no newer
payment made from it, and none that is matched with it. If that line is no longer there,
or was read in another way, the cancelled payment can't be amended. Create the payment
from the new line instead.

If two files overlap, the lines that they share belong to the statement that was
imported first. After you delete that one, import the later file again and replace
its statement: that brings the shared lines back.

Over the API, name the statement in `replaces` when you import a file, also a
corrected one, or delete the statement like any other record:
`DELETE /api/v1/resource/payments.BankStatement/{id}`.

## Reconciliation

Open **Accounting → Bank Reconciliation** and choose a bank account. The
left pane lists the statement lines, the right pane the candidate
payments for the selected line, with an automatic suggestion score:

- the candidate must move in the same direction (deposit/Receive,
  withdrawal/Pay) and still have enough unmatched amount;
- exact amount scores 60, a partial remaining amount 45;
- a shared non-empty reference scores 25;
- the payment date scores up to 15, dropping by two per day; candidates
  dated more than seven days away are not suggested at all.

Match a line to a payment, or create, submit and match a payment from
the line (direction, amount, bank account, party and reference
prefilled). Many statement lines may settle one payment until its amount
is used up. A matched line is locked: un-match it before editing or
deleting it, and a payment matched to a line cannot be cancelled until
that line is un-matched. The summary shows the GL bank balance as of the
statement closing date, converted to the bank account's currency and
rounded with its places, the statement closing balance, their difference
and the unmatched amount. If the ledger service or a required exchange
rate is unavailable, the GL side reports **Unavailable** instead of a
false zero.

Matching is atomic: the line and the payment are row-locked, so two
people cannot over-match the same payment.

## Roles

| Role                | Reads                         | Writes                                                         |
| ------------------- | ----------------------------- | -------------------------------------------------------------- |
| Tenant Admin        | Everything                    | Everything                                                     |
| Payments Manager    | Payments, settings, bank data | Entries, settings, bank accounts and statements                |
| Payments User       | Payments and settings         | Creates and submits payments; edits only own drafts, no cancel |
| Bank Reconciliation | Payments (read) and bank data | Bank accounts, statements, lines, matching                     |

Everybody in the table can print payments, except Bank Reconciliation.

Payment staff also need the accounting and invoicing read roles (for
example `Accounts User` and `Invoicing User`) to pick chart accounts and
open the invoices they settle. See [Payments
administration](../administration/payments.md).
