---
title: Users and invitations
sidebar_position: 3
---

Tenant Admins manage the people in their tenant under **Users** (header
menu, rail, or `/app/admin/users`). Everything there is tenant-scoped: you
only ever see your own tenant's members, and another tenant's users,
emails, or invitations never appear — unknown ids simply read as "not
found".

## Inviting a colleague

**Invite user** sends an invitation email through the auth sidecar and
stores the invitation with the tenant and the initial roles (or a role
profile). The email links to `/accept-invitation?token=…`: the invitee
only chooses a password. The token in the link identifies them (the
address never appears in the link or on the page), proves they own the
address and marks it verified, and signs them in; they then see their
pending invitations and accept to join the tenant with exactly the roles
you chose. A link works once and for 7 days: a used, wrong or expired
link shows an error and signs nobody in. The link only ever sets the
first password: once the account has one (through recovery or an
admin), every unused invitation link of it stops working, and revoking
the last pending invitation for the address ends its link too. Inviting
the address again (or resending) before they have a password mails a
fresh link that replaces the old one. Inviting someone who already uses JustERP in another
tenant works the same way: they accept with their existing account and
gain a second membership — no new login needed.

> **Self-hosting requirement.** Invitations are only safe when an email
> address proves its owner: keep public sign-up off on the auth sidecar
> (`AUTH_SIGNUP_ENABLED=false`, the default) or require every new address
> to confirm its email before it can sign in
> (`AUTH_REQUIRE_EMAIL_VERIFICATION=true`, the default). While
> neither holds, inviting, resending, listing your own pending invitations
> and accepting all refuse with a `409
invitations_unsafe_auth_configuration` error, and invitations created
> for an address that already has an unconfirmed user can only be accepted
> after that address is confirmed.

- An invitation can be **resent** (pending only) and **revoked**.
  Revoked or expired invitations can never be accepted.
- Invitations expire after 7 days.
- To avoid turning the endpoint into a mail cannon, a tenant can create
  at most **20 invitations per rolling hour** (further attempts get a
  `429`). The limit is documented on the endpoint and needs no
  configuration.
- Inviting the same address twice refreshes the pending invitation
  instead of creating a parallel one.
- Mail goes through the same SMTP relay as notifications
  (`JUSTERP_SMTP_*`). If email delivery is not configured (typical for
  local development), the user and the invitation are still created and
  the invitation is listed as pending but undelivered; the dialog says so
  instead of failing.

## Members

The directory shows name, email, roles and profiles, last sign-in, and
status, with search and status/type filters. Opening a member shows the
detail page: direct roles, profile assignments, user type, sessions, and
the access actions below.

## Deactivate, reactivate, remove

**Deactivate** revokes access immediately: the member's token stops
working on the very next request. Whoever still works in another company goes on
there: the app says so once and opens that one. Everybody else is signed out of
all devices shortly after and sees a page that no company lets them in.
History is kept, and reactivation restores access. **Remove** goes further and deletes the membership (roles and profile assignments)
while keeping the history row.

The last administrator can never be deactivated, removed, or demoted —
the action fails with a 400 explaining why. Give another member an admin
role first. You also cannot deactivate or remove your own membership.

## Sessions and password resets

The detail page lists a member's active sessions with device facts (IP,
user agent) and last activity. **Sign out everywhere** revokes every
session of the member at once. **Force password reset** sends the member
a password-recovery email through the auth sidecar, linking to
`/reset-password?token=…` (it needs the `JUSTERP_SMTP_*` relay).

Members manage their own sign-in on their profile page: changing the
password needs the current one and signs out their other sessions,
changing the email sends a confirmation link to the new address, and
**Sign out everywhere** ends every one of their own sessions.

## User types

A member is a **system user** or a **portal user**. Today the flag is only
recorded, listed, and filterable — portal access itself arrives in a
later release, and the flag carries no access changes yet.

## Per-user settings

Default company, language, and time zone are stored per membership and
edited by the user from their profile menu (see "Your profile"). Without a
time zone of their own, a user has the one of the
[company](./languages.md#time-zone).
