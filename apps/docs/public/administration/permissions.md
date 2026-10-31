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
global (such as a currency table).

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

## Permission inspector

`GET /api/v1/permissions/inspect` answers "can user X do action Y on
document Z, and why". It returns the verdict plus one entry per layer —
module profile, role rights, if-owner, permlevel, record rules, user
permissions, shares, and the final document-visibility check — naming
which layer allowed or denied. Only tenant admins may call it, and only
for users of their own tenant.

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
