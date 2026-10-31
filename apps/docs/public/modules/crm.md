---
title: CRM
sidebar_position: 1
---

The CRM module (`crm`, version 0.2.0) keeps your customer master data. It
depends on `core` and is enabled per tenant (see
[Managing modules](../administration/modules.md)). When enabled, a
**Customers** entry appears in the sidebar under Sales, and a Customers
tile on the Home page.

## The Customer record

| Field         | Meaning                                              |
| ------------- | ---------------------------------------------------- |
| Customer name | The customer, required. Doubles as the record title. |
| Email         | Contact email.                                       |
| Phone         | Contact phone.                                       |
| Status        | `Lead` (default), `Active`, or `Inactive`.           |
| Notes         | Free text.                                           |

Record names are assigned automatically as `CUST-00001`, `CUST-00002`, and
so on.

## What you can do

- **List** customers: search by name, filter by status, sort any standard
  column, page through 20 at a time. The default sort is most recently
  modified.
- **Board** customers by status on the Kanban view: drag cards between
  columns, or use each card's **Move to** menu with the keyboard.
- **Create** a customer with the list's **New** button (or **Sales / New
  Customer** in the command palette) — name is the
  only required field.
- **Edit** any field and **Save**. Customers have no submit step: changes
  apply immediately.
- **Comment and @mention** colleagues on the Activity panel; the full
  history of each customer is there too.
- **Add custom fields** (Tenant Admin) with Customize — for example a
  loyalty tier select — exactly as described in
  [Custom fields](../administration/custom-fields.md).

## Who can do what

- **Tenant Admin** — everything on customers.
- **Sales User** — read, create, and edit customers.
- **Sales Manager** — as Sales User, plus delete, export, and print.

Export and print grants exist but the toolbar's **Import** and **Export**
buttons are disabled in this build (“Import is not available in this
build”) — see [What is not available yet](../not-available-yet.md).
