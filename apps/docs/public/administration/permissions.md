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

## The roles that exist today

| Role          | Scope                           | What it can do                                                  |
| ------------- | ------------------------------- | --------------------------------------------------------------- |
| Tenant Admin  | every record type in the tenant | Everything, including customizing fields and deleting records.  |
| Sales User    | Customers                       | Read, create, and edit customers.                               |
| Sales Manager | Customers                       | Everything a Sales User can do, plus delete, export, and print. |

On Companies and Comments only Tenant Admin has rights today. The submit
and cancel grants exist in the metadata but do nothing yet, because no
shipped record type uses the submit lifecycle (see
[Working with documents](../working-with-documents.md)).

Field-level tiers (permlevels) and per-record rules exist in the platform
design, but no shipped module restricts individual fields or individual
records today — rights are per record type per role.

## How someone gets a role

A tenant's first admin gets the **Tenant Admin** role when the tenant is
created:

```bash
erp tenant create demo --admin-email admin@example.com
```

Inspecting who has what is a platform-owner command,
`erp tenant show <slug>`, which lists a tenant's modules, users, and
roles. There is no self-service page for granting roles in this build —
adding a member to a role is done by the platform owner directly in the
database (`core.role` / `core.user_role`), and a roles UI is tracked for a
later ticket (see [What is not available yet](../not-available-yet.md)).

## Tenants can only tighten

Modules ship their default grants (listed above); a tenant may narrow them
with `permission_rule` customizations but never widen them. Customization
rules are metadata written by module developers, not something admins edit
in the UI.
