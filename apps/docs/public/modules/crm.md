---
title: CRM
sidebar_position: 1
---

The CRM module (`crm`, version 0.3.0) keeps your customer master data
and your sales pipeline. It needs only the kernel and is enabled per tenant
(see [Managing modules](../administration/modules.md)). When enabled, a
**Customers** entry appears in the sidebar under Sales, alongside
**Contacts**, **Leads** and **Opportunities**.

## The records

### Customer

The company or person you sell to. Record names are assigned
automatically as `CUST-00001`, `CUST-00002`, and so on.

| Field         | Meaning                                              |
| ------------- | ---------------------------------------------------- |
| Customer name | The customer, required. Doubles as the record title. |
| Kind          | `Company` (default) or `Person`.                     |
| Email         | Contact email.                                       |
| Phone         | Contact phone.                                       |
| Tax ID        | Tax identifier.                                      |
| Website       | Website URL.                                         |
| Industry      | Free-text industry, offered as a filter.             |
| Status        | `Lead` (default), `Active`, or `Inactive`.           |
| Tags          | Free-text tags.                                      |
| Notes         | Free text.                                           |

### Contact

A person at a customer. Each contact links to exactly one customer
(`CONT-00001`, …); at most one contact per customer is the **Primary
contact** — marking a second one is refused with a conflict error.

### Address

A billing, shipping, or other address linked to a customer or a contact
(`ADDR-00001`, …). Every address needs at least one of the two links.
The country is a plain ISO code (for example `DE`, `US`) for now.

### Lead

Unqualified business (`LEAD-00001`, …): a name, a company, contact
details, a source, and a status of `New` (default), `Contacted`,
`Qualified`, or `Lost`. Move leads across the **Kanban board** grouped
by status, then convert the good ones (below).

### Opportunity

A qualified deal with a customer (`OPP-00001`, …): a name, the customer,
a stage of `New`, `Qualified`, `Proposal`, `Negotiation`, `Won`, or
`Lost`, the expected value and currency (a plain 3-letter code such as
`EUR`), the expected close date, and the win probability (0–100). Move
opportunities across the **Kanban board** grouped by stage.

## Converting a lead

Open a lead and press **Convert to opportunity** in the **Lead
conversion** panel below the form. The conversion:

- marks the lead `Qualified` and records what was created on it (these fields
  are read-only);
- creates an **Opportunity** for the deal;
- creates a **Customer** (named after the company, or the person) and a
  **Contact** (marked primary), unless you convert into an existing
  customer through the API.

Converting an already-converted lead is refused with a conflict that
points at the created records, so double-clicking (or retrying) never
creates duplicates.

Developers: the same conversion is available as
`POST /api/v1/m/crm/leads/{id}/convert` (see the
[API reference](../api-reference/paths.md)); it accepts a JSON body to
rename the created records, set the amount, currency, close date and
probability, skip the customer or contact creation, or link an existing
customer via `customer_id`.

## What you can do

- **List** every record type: search by name, filter by status, stage,
  kind or owner data, sort any standard column, page through 20 at a
  time. The default sort is most recently modified.
- **Board** leads by status and opportunities by stage on their Kanban
  views: drag cards between columns, or use each card's **Move to** menu
  with the keyboard.
- **Create** any record with the list's **New** button — only the title
  field (and the customer link on contacts, opportunities and most
  addresses) is required.
- **Edit** any field and **Save**. CRM records have no submit step:
  changes apply immediately.
- **Comment and @mention** colleagues on the Activity panel; the full
  history of each record is there too.
- **Add custom fields** (Tenant Admin) with Customize, exactly as
  described in [Custom fields](../administration/custom-fields.md).

## Who can do what

- **Tenant Admin** — everything on every CRM record.
- **Sales Manager** — as Tenant Admin: read, create, edit and delete
  everything, plus export and print.
- **Sales User** — read and create everything, but edit only records
  they own (records created by someone else are read-only for them).
  They can print every record.
  Converting someone else's lead is refused.

With the import and export module, Sales Managers and Tenant Admins see the
list toolbar's **Export** button. A Sales User sees **Import** only, because
the role may create records but not export them. See
[Importing and exporting](import-export.md).
