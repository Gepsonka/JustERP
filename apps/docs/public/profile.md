---
title: Your profile
sidebar_position: 4
---

Your profile lives in the header menu under **Profile** (`/app/profile`).
Nobody else's profile is ever visible or editable to you — the endpoints
only ever return and update your own membership.

## What you can change

- **Display name** — shown across the app.
- **Language** — pick from the supported languages, including Hungarian
  (`hu`, beta machine-assisted draft pending native review). Regional
  variants such as `de-AT` fall back to their base language. Your tenant
  admin may restrict the available list. The switch is immediate and is
  remembered for your membership; the browser language is used only
  before you choose. The same switcher is available on the sign-in page.
- **Time zone** — a city such as `Europe/Budapest`. Every date with a time is
  shown and entered on its clock, and it decides which day "today" is: on
  forms and lists, in filters, the calendar and histories, and in reports,
  files, prints and e-mails that you ask for. Leave it empty to use the time
  zone of your company, or of your device when the company has none. See
  [Dates and times](./working-with-documents.md#dates-and-times).
- **Default company** — used as the default where a company is asked for.

## Dates, numbers and money

Dates, numbers and money follow your language's CLDR rules: Hungarian
uses `2026. 01. 02.`, a decimal comma and a space for thousands, while
HUF displays without fillér (EUR keeps two places). API exports stay
machine-readable and locale-independent.

You type numbers the way they are shown. Numbers you paste may come from
another language: `1.234,56`, `1,234.56` and `1 234,56` are all read as
the same number. `1.234` can mean two things. It is then read by your
language's rules, and a note below the field says how, so please check it.

## When your session ends

If your session ends while a form has unsaved changes, the page stays
open and says so. Sign in again in a new tab, go back and save.

If you switched to another tenant in another tab, a page you were still
filling in stays open too. It is never saved into the new tenant: switch
back to save it, or choose **Go on in the new company** to leave it.

## Password and email

Changing the **password** happens right on the page — no ticket, no
admin needed. Enter your current password and the new one; your other
devices are signed out. Changing the **email** takes two steps: a
confirmation mail goes to your current address (naming the new one);
following it sends a verification link to the new address, and
following that changes your email. Sign in with the new address from
then on.

## Sign out everywhere

**Sign out everywhere** revokes every one of your sessions through the
auth sidecar, then signs you out locally too. Use
it when you lose a device or suspect someone else is signed in as you.
Short-lived access tokens expire on their own; the per-request membership
check rejects them immediately once the sessions are gone.
