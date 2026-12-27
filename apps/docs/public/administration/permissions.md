---
title: Permissions
sidebar_position: 2
---

Access is controlled by **roles**: a named set of rights on each record
type (read, create, write, delete, plus submit, cancel, and the document
rights amend, email, report, import, export, print, share, and
set user permissions where they apply). Your roles travel in your sign-in
token, so the API checks them on every request — there is no way around
them through the web app or the API. If a check fails you get a 403
naming the missing right, for example when opening a list you may not
read.

## User Permissions (record scoping)

A **User Permission** restricts a user to specific records of a linked
record type — for example `Company = Acme GmbH`. The restriction applies
automatically everywhere that record type is linked: lists, reads,
link search, aggregates, and writes (creating or pointing at any other
record is rejected with 403). Each rule can apply to all record types or
only selected ones, and one rule per record type may be marked the
**default**, pre-filling new documents. A link field can opt out with
`ignore_user_permissions: true` in its metadata, for links that must stay
global (such as a currency table). A User Permission only takes away from what
a role allows; it never gives access to anything by itself.

A link field that a Tenant Admin adds with a
[configuration file](custom-fields.md#fields-from-a-configuration-file) can opt
out the same way. That gives nobody a new power: Tenant Admins can remove any
User Permission anyway. The opt-out counts for everyone, service accounts with a
limit included.

## Role Profiles and Module Profiles

A **Role Profile** is a named bundle of roles (for example "Warehouse
Staff"). Assigning the profile to users keeps their roles in sync: when
the profile changes, every assigned user's roles update on their next
request (role claims in the sign-in token are only a hint; the engine
reads current roles every time).

A **Module Profile** lists blocked modules for a user. Blocked modules
disappear from navigation and every API call to their record types
returns 403, whatever the user's roles allow. This is independent of
tenant module enablement, which switches modules off for everyone.

## Document sharing

Any document can be shared with one user — or with everyone in the
tenant — granting read, and optionally write, submit, or re-share rights
outside the recipient's roles. Sharing needs the `share` right on the
record type, and (unless you are a System Manager) you can only grant
rights you hold yourself. Shares are audited and revocable, and shared
documents appear in the recipient's lists automatically.

A share only adds: it opens its one document and never hides another. The
recipient sees the document's basic fields, its rows included, but none that
need a higher permission level. They can change or submit it only if the share
says so, or if their own role gives them that right **and** lets them see the
document without the share. Cancelling and deleting always need the role.

Whoever passes a document on can only hand out rights they hold on that
document themselves. That includes its rows: if your role may not see (or
edit) the lines of an order, you cannot share the order (or share it for
editing), unless it was shared with you that way.

## Rows of a document

The lines of an order, an invoice or any other document follow that
document. Whoever cannot open the order cannot see its lines either: not in
a list or search of lines, a chart, a report, an export or a print, and not
through a comment or file on a line. Sharing works the same way: share the
order, and its lines come with it; a line cannot be shared alone. If a role
may not see the table field itself, the lines in it are hidden as well.

## Permission inspector

The **Permission inspector** page (and `GET /api/v1/permissions/inspect`
behind it) answers "can user X do action Y on document Z, and why".
It returns the verdict plus one entry per layer — module profile, role
rights, if-owner, permlevel, record rules, user permissions, shares,
and the final document-visibility check — naming which layer allowed
or denied. Only tenant admins may use it, and only for users of their
own tenant.

## Exporting

Seeing records and taking them away in bulk are two different rights. Whoever
may read a list can page through it on screen; the **export** right decides who
may have it as a file. It is checked by the server, and the web app shows the
buttons only to people who hold it:

| What leaves                                                                                            | Right it needs                                                                           |
| ------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| **Export** on a list                                                                                   | `export` on the record type                                                              |
| CSV and XLSX of a saved report                                                                         | `export` on **every** record type the report shows, linked ones included                 |
| **Export CSV** on Trial Balance, Profit and Loss and Balance Sheet                                     | `export` on General Ledger entries                                                       |
| Printing a document or a list, and printing labels                                                     | `print` (see [Printing](../modules/printing.md)); a list print holds what the list shows |
| [Personal data export](../modules/compliance.md) and configuration as code                             | the Tenant Admin role                                                                    |
| Reports and dashboards on screen, lists, and requests of the API or an [AI agent](../api/ai-agents.md) | `read`: they answer page by page, not as a file                                          |

If a grant gives `export` only on a person's own records, their list export
holds only those, and report and statement files, which cannot be split that
way, are refused.

The right is checked again when the file is made and when it is fetched.
Somebody who lost it in the meantime, or may no longer see something in the
file, gets nothing.

## The roles that ship

Roles come with the modules, so a tenant has those of the modules in its build.
The table says what each may do on the record types of the module named. "All
rights" means read, create, edit, delete, export and print, plus submit and
cancel on record types that have them. Every right except the ones named is
missing: a role whose row does not say **export** cannot export.
Whoever works with a document may print it; roles that only read it, such as Bank
Reconciliation on payments, may not.

When an update adds a right to a shipped role, companies that kept the shipped
row get it at once. A row your company has saved itself stays as it is, so tick
the new right there, or reset the row to the shipped one. That goes for
**print** too: if somebody with one of these roles gets a 403 when printing,
look for a row your company saved.

| Role                          | On                                            | What it can do                                                                                                                                                                     |
| ----------------------------- | --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Tenant Admin                  | every module                                  | All rights, and customizing fields. Records the system writes itself (ledgers, balances, computed taxes) can be read and exported, not edited.                                     |
| Sales Manager                 | CRM, Sales                                    | All rights.                                                                                                                                                                        |
| Sales Manager                 | Reporting                                     | Read, create, edit, delete and export reports and dashboards.                                                                                                                      |
| Sales User                    | CRM, Sales                                    | Read and create everything, edit their own records, submit orders and delivery notes, print everything.                                                                            |
| Sales User                    | Reporting                                     | Read and run reports and dashboards.                                                                                                                                               |
| Stock Manager                 | Inventory, Labels                             | All rights; stock levels and the stock ledger can be read and exported.                                                                                                            |
| Stock User                    | Inventory                                     | Read everything, create and submit stock entries, edit their own, print items and stock entries.                                                                                   |
| Stock User                    | Sales                                         | Read everything, create, submit and print delivery notes, edit their own.                                                                                                          |
| Purchase Manager              | Purchasing                                    | All rights; reads the purchasing settings.                                                                                                                                         |
| Purchase User                 | Purchasing                                    | Read and create everything, edit their own records, submit receipts, print everything.                                                                                             |
| Director                      | Purchasing                                    | Read everything, edit and approve purchase orders above the limit, and print them.                                                                                                 |
| Accounts Manager              | Accounting                                    | All rights; fiscal periods can be edited, the general ledger and account balances only read and exported.                                                                          |
| Accounts Manager              | Exchange rates, Hungarian tax                 | Read; exports exchange rates.                                                                                                                                                      |
| Accounts User                 | Accounting                                    | Read everything, create, submit and print journal entries, edit their own.                                                                                                         |
| Invoicing Manager             | Invoicing                                     | All rights; edits the invoice settings. Tax lines can be read and exported.                                                                                                        |
| Invoicing Manager             | Hungarian tax                                 | Read.                                                                                                                                                                              |
| Invoicing User                | Invoicing                                     | Read everything, create, submit and print invoices, edit their own.                                                                                                                |
| Payments Manager              | Payments                                      | Read, create, edit, delete and export everything; submit, cancel and print payments; edit the payment settings.                                                                    |
| Payments User                 | Payments                                      | Read everything, create, submit and print payments, edit their own.                                                                                                                |
| Bank Reconciliation           | Payments                                      | Read everything, create and edit bank accounts and statements, delete statements.                                                                                                  |
| Administrator, System Manager | Master data, Exchange rates                   | All rights on master data; read and export exchange rates, edit their settings and start a fetch. They also open **Access control**, but have no rights on other modules' records. |
| All (every member)            | Master data, Exchange rates, Labels, Printing | Read. Printing labels is included.                                                                                                                                                 |

Companies, comments, tax settings, notification templates and webhook
subscriptions belong to Tenant Admin alone. Comments on a document are open to
everybody who may read the document; see
[Working with documents](../working-with-documents.md).

"Edit their own" means the records a person created. Changing, submitting and
deleting do not check that yet: whoever can open a colleague's record can change
it too, so do not rely on it to protect records. The **submit** and **cancel** rights matter for journal
entries, stock entries, sales and purchase invoices, payments, purchase orders
and receipts, sales orders and delivery notes; other record types have no such
step.

Of the shipped record types only the print log uses a higher permission level:
which document was printed, in which version, and the error are at level 1, and
only Tenant Admin sees them there. No per-record rules are shipped. A tenant
can add both.

## Managing access (admin UI)

Tenant admins (the `Tenant Admin` role, or the `Administrator` /
`System Manager` standards) manage everything above from **Access
control** in the user menu — also reachable from the command palette.
A member without an admin role sees none of it: direct URLs show a
plain 403 message.

- **Permission matrix**: pick a record type and see every role × right
  × permission level, with the module default beside the tenant
  override on each cell. Toggle rights as a draft, review the preview,
  then save per row; saving writes a tenant `permission_rule`. Rows the
  module never granted stay denied — the matrix explains the ceiling
  before saving. "Reset" on a row deletes the override (back to the
  module default); the `if owner` badge marks grants that apply only to
  documents the member created. Level 0 must be granted before higher
  levels apply.
- **Roles**: list every role with member counts, create custom roles
  with the desk-access flag, and edit them. Standard roles
  (`Administrator`, `System Manager`, `All`, `Guest`, and the legacy
  `Tenant Admin`) are marked and protected: they cannot be renamed or
  deleted, and the last `Administrator` grant cannot go.
- **Role profiles**: named role bundles with a live count of assigned
  members. Changing a bundle updates every assigned member's roles on
  their next request.
- **Module profiles**: blocked-module bundles; assigning one hides
  those modules in navigation and returns 403 from the API, whatever
  the member's roles allow.
- **User Permissions**: list each member's restrictions, add one with a
  record search (apply to every linked record type or only selected
  ones, optional default), apply one restriction to many members at
  once, and remove with confirm. Changes apply on the member's next
  request.
- **Inspector**: the permission inspector page described above.
- **Sharing**: the Share action on any record form (visible when you
  hold the `share` right there) shares the document with a member or
  the whole tenant, lists current shares, and revokes with confirm.
- **Service accounts**: identities for programs, with scopes instead of
  roles; see [Service accounts](service-accounts.md).

Every change is written to the audit log, and takes effect on the next
request — there is nothing to publish or restart.

User invitations, deactivation, portal users, and the "view as user"
preview are not part of this build (see
[What is not available yet](../not-available-yet.md)).

## How someone gets a role

A tenant's first admin gets the **Tenant Admin** role when the tenant is
created:

```bash
erp tenant create demo --admin-email admin@example.com
```

Inspecting who has what is a platform-owner command,
`erp tenant show <slug>`, which lists a tenant's modules, users, and
roles. Tenant admins then grant access themselves: assign members to
role profiles (and manage custom roles) in Access control, as described
above.

## Tenants can only tighten

Modules ship their default grants (listed above); a tenant may narrow them
with `permission_rule` customizations but never widen them — the
Permission matrix is the UI over those customizations, and the §8 ceiling
rejects anything above the module grant.
