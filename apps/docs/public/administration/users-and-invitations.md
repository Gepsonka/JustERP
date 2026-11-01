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

**Invite user** sends an invitation email through Supabase Auth and stores
the invitation with the tenant and the initial roles (or a role profile).
The invitee clicks the email link, lands on the **accept-invitation**
page, optionally sets a password, and joins the tenant with exactly the
roles you chose. Inviting someone who already uses JustERP in another
tenant works the same way: they accept with their existing account and
gain a second membership — no new login needed.

> **Self-hosting requirement.** Invitations are only safe when a Supabase
> Auth email address proves its owner: either disable public sign-up
> (`[auth] enable_signup = false`) or require every new address to confirm
> its email before it can sign in (`mailer_autoconfirm = false`). While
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
- If email delivery is not configured (typical for local development),
  the invitation is still stored and the invitee accepts from the
  accept-invitation page; the dialog says so instead of failing.

## Members

The directory shows name, email, roles and profiles, last sign-in, and
status, with search and status/type filters. Opening a member shows the
detail page: direct roles, profile assignments, user type, sessions, and
the access actions below.

## Deactivate, reactivate, remove

**Deactivate** revokes access immediately: the member's token stops
working on the very next request, and their sessions and refresh tokens
are revoked. History is kept, and reactivation restores access. **Remove**
goes further and deletes the membership (roles and profile assignments)
while keeping the history row.

The last administrator can never be deactivated, removed, or demoted —
the action fails with a 400 explaining why. Give another member an admin
role first. You also cannot deactivate or remove your own membership.

## Sessions and password resets

The detail page lists a member's active sessions with device facts (IP,
user agent) and last activity. Per-session remote sign-out is not
possible in this Supabase version, so **sign out everywhere** revokes
every session and refresh token at once. **Force password reset** sends
the member a password-recovery email through Supabase Auth (it needs SMTP
in the Auth configuration).

## User types

A member is a **system user** or a **portal user**. Today the flag is only
recorded, listed, and filterable — portal access itself arrives in a
later release, and the flag carries no access changes yet.

## Per-user settings

Default company, language, and time zone are stored per membership and
edited by the user from their profile menu (see "Your profile").
