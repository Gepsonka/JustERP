---
title: Notifications inbox
sidebar_position: 6
---

The header bell and the Notifications page keep you posted: mentions,
assignments, and whatever your modules notify you about. Email is an
opt-in copy of the same inbox — see [Email preference](#email-preference).

The inbox is the optional `notifications` module (`standard` includes
it; `minimal` has no bell, no history page and no notification
endpoints). A tenant that has not enabled the module sees neither —
the shell shows no bell and makes no inbox request — while comments
and mentions keep working.

## The bell

The bell in the top-right header shows how many notifications are
unread. Opening it previews the newest rows; each row jumps to the
record it refers to. **Mark all read** clears the badge, and **View all
notifications** opens the full history. An empty inbox reads "No new
notifications". On narrow screens the bell is replaced by the bottom
**Alerts** tab, which opens the history page directly.

The bell arrives through the `app.header.actions` slot: the module
contributes `NotificationsBell` there, and the kernel shell renders
the slot generically (empty when the module is absent).

## The history page

**Notifications** (`/app/notifications`, feature `notifications.inbox`)
lists every notification newest first, with the unread rows
highlighted. Each row shows the rendered subject and body
plus when it arrived; rows that belong to a record link to it, the
rest point back at the inbox.

- **Unread only** toggles between the full history and just the unread
  rows.
- **Mark all read** clears the whole inbox badge at once; the per-row
  **Mark read** and **Delete** buttons act on one row.
- **Load older** pages back through history twenty rows at a time.
- A failed load says so and offers a **Retry** instead of a blank page.

You only ever see your own rows: opening another user's notification
link answers `404`, the same as a record you may not read.

## Email preference

Every user decides whether notifications also arrive by email.
Untick **Email me about mentions and updates** at the top of the
history page to keep in-app only; tick it again to resume email. The
choice is per user and takes effect for notifications created
afterwards — already-queued emails still send.

## When a record is anonymized

A notification can quote the record it is about. When that record is
[anonymized](../administration/compliance.md#anonymization), the text goes from the
notification and its email, and the row says so. An email that was still waiting is
not sent.

Tenant admins manage templates and the SMTP relay in
[Notifications administration](../administration/notifications.md).

## Notifying users from module code

Hooks, jobs, routers and services notify users through the optional
feature — never by importing the module — so the call degrades to a
typed skip when the tenant has not enabled notifications
(`ARCHITECTURE.md` §9.12):

```python
result = await ctx.features.call(
    "notifications.send",
    connection,
    tenant_id=tenant_id,
    template="comment_mentioned",
    context={"commenter": "Ada", "document_label": "crm.Customer", "excerpt": "hi"},
    recipients=[user_id],
    channels=["in_app"],
    link_entity="crm.Customer",
    link_id=customer_id,
    fallback="skip",
)
```

A notice leads to the record of `link_entity` and `link_id`, or to the page of
`link_page`, a path inside the app such as `/app/files`.

The text goes when the linked record is anonymized. If it quotes other records, name
them: `records=[record_name("crm.Lead", lead_id)]` (`erp_core.sdk`, since SDK 1.27.0).
A notice without a linked record loses its text with every anonymization, because
nobody can tell whom it quotes; pass `records=()` if it quotes nobody.

In-app rows are created atomically with the caller's transaction and
email is queued for the worker — never sent inline. Recipients must
all belong to the caller's tenant (another tenant's user id is
refused), a single call is capped at 100 recipients, and unknown
template keys are rejected.

Templates also see a `theme` variable with the tenant brand
(`theme.colors.primary`, `theme.colors.primary-foreground`,
`theme.colors.highlight`, `theme.colors.highlight-foreground` plus
the brand `id` and `name`), so letterheads and notification footers
stay consistent with the screen. An explicit `theme` key in `context`
wins; otherwise the tenant theme fills it in. A corrupt stored theme
row degrades to the built-in tokens instead of failing the send.
