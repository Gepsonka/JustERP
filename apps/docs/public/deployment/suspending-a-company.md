---
title: Suspending a company
sidebar_position: 6
---

# Suspending a company

Whoever runs the service can stop all work in one company and reopen it later.
Nothing is deleted.

```bash
erp tenant suspend acme --reason "unpaid since May"
erp tenant resume acme --reason "paid on 3 June"
```

The commands need `DATABASE_URL`, like every `erp tenant` command. There is no
button for it in the app and no API call: the company's own administrators can
neither suspend nor reopen it. The reason is required. It goes to the company's
audit log, **where its administrators can read it**.

## What stops

- **People and service accounts** are refused with their next request, also
  those who are signed in: `403` with the type `tenant_suspended`. Service
  accounts get no new token.
- **The app** shows a page that says so. Whoever works in another company too
  can switch to it there, and everybody can sign out. What was typed and not yet
  saved stays: a changed record in sight, everything else, such as a comment or an
  open dialog, under that page until the company is reopened. Reloading, switching
  the company or signing out discards it. A save whose answer got lost is not
  made twice when it is repeated after reopening, provided that is within 7 days:
  requests are remembered that long.
- **Background work** waits. A job that is already running finishes, no other
  one starts. Emails and webhooks that were on their way go out after the company
  is reopened, except webhook deliveries that are older than 24 hours by then: they
  [end as `expired`](../administration/webhooks.md) and can be sent again by hand. A print, report or import that has waited too long by then has
  failed or expired and is started again by hand.
- **Schedules** are skipped, such as the daily reorder check. They are not made
  up for: after reopening, each runs at its next regular time.
- **Invitations** to the company aren't listed and can't be accepted. An account
  belongs to the person, so signing in, resetting the password and working in
  other companies go on.

## What goes on

- Cleaning: rows and files whose time is up are deleted as always, such as old
  audit entries, exports and finished webhook deliveries.
- **Download links** handed out before. They lead straight to the file storage,
  which knows nothing of companies, and end by themselves: after 5 minutes for
  prints, labels and reports, and after 15 minutes for attachments
  (`ATTACHMENTS_URL_EXPIRY_SECONDS`) and full exports
  (`COMPLIANCE_DOWNLOAD_URL_TTL_SECONDS`). No new ones are made.

## When the law asks for something meanwhile

Requests to [export or anonymize](../administration/compliance.md) somebody's
data don't wait for an unpaid bill. Both are done in the app by an administrator
of the company:

1. Reopen the company with a reason that says why, such as
   `erp tenant resume acme --reason "anonymization request of 3 June"`.
2. Let the administrator run it, and wait until the run is finished.
3. Suspend the company again.

In between, everybody can work in it, and the jobs that waited run.
