---
title: Your profile
sidebar_position: 4
---

Your profile lives in the header menu under **Profile** (`/app/profile`).
Nobody else's profile is ever visible or editable to you — the endpoints
only ever return and update your own membership.

## What you can change

- **Display name** — shown across the app.
- **Language** — pick from the supported languages; regional variants such as `de-AT` fall back to their base language. Your tenant admin may restrict the available list.
- **Time zone** — an IANA name such as `Europe/Vienna`.
- **Default company** — used as the default where a company is asked for.

## Password and email

Changing the **password** happens right on the page through Supabase
Auth directly — no ticket, no admin needed. Changing the **email**
uses Supabase's confirmation flow: confirm from both inboxes, then sign
in again with the new address.

## Sign out everywhere

**Sign out everywhere** revokes all of your sessions and refresh tokens
through Supabase (global sign-out), then signs you out locally too. Use
it when you lose a device or suspect someone else is signed in as you.
Short-lived access tokens expire on their own; the per-request membership
check rejects them immediately once the sessions are gone.
