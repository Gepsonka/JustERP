---
title: Notifications (operator notes)
---

Implementation notes for the notification subsystem (issues #54, #225,
`ARCHITECTURE.md` §10.5 and §20). The feature is the optional
`notifications` module now: install it (`erp modules install notifications`)
and enable it per tenant before any of the below exists. Tenant-facing
behaviour lives in the [public admin guide](/administration/notifications)
and the [module guide](/modules/notifications).

## Pieces

| Piece                                                    | Location                                                                                            |
| -------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| Template rendering, service, SMTP settings, delivery job | `modules/notifications/src/erp_notifications/`                                                      |
| Module default templates                                 | same package, `default_templates/*.yaml`, loaded by `defaults.py`                                   |
| Template validation hooks                                | same package, `hooks.py`, registered by `NotificationsModule`                                       |
| Feature wiring (`notifications.send/inbox/email`)        | same package, `__init__.py` (`ctx.features.provide`)                                                |
| Inbox REST endpoints                                     | same package, `api.py` (relative paths; mounted at the stable `api_prefix` `/api/v1/notifications`) |
| Mention wiring (optional feature call)                   | `apps/api/src/erp_api/resource/comments.py` (`_notify_mentioned`)                                   |
| Metadata entity + permissions + navigation               | `modules/notifications/metadata/`, `modules/notifications/module.yaml`                              |
| Tables                                                   | `modules/notifications/migrations/0001_init.sql` (schema `notifications`)                           |
| Bell, history page                                       | `modules/notifications/frontend/src/` (`app.header.actions` slot, `/app/notifications` route)       |
| pgTAP                                                    | `db/tests/037_notifications_test.sql`                                                               |

## Flow

`notifications.send` runs inside the caller's transaction: it resolves
recipients (explicit users, a role's current members, or both —
every id must belong to the caller's tenant), renders the subject
and body once per template, inserts one `notifications.notification` row per
recipient, and for the `email` channel inserts one
`notifications.notification_email` outbox row per recipient who has not
opted out. Email rows are claimed by the `notifications.send_email`
job (queue `default`, full-jitter backoff, six attempts,
then `dead`); `notifications.prune` deletes terminal email rows
older than the retention window.

Callers never import the module: the kernel's comment mention path and
any module code use `ctx.features.call("notifications.send", ...,
fallback="skip")`, so with the module absent the call degrades to a
typed skip and comments still work.

## Secrets and settings

SMTP comes from `JUSTERP_SMTP_*` environment settings only — no
secret ever lands in the database (the outbox stores the rendered
subject and body, never credentials). The recipient address is read
at send time by `erp_notifications.service.recipient_email(conn,
tenant_id=..., user_id=...)`, and `notify` resolves all its email
recipients in one lookup, both through the SDK's `member_emails`
(`erp_core.kernel.directory`): only a user holding a role in that tenant
gets an address, and the address comes from the sign-in service's internal
API (identity data lives in its own database, ADR 0012), so the worker needs
`AUTH_INTERNAL_URL` and `AUTH_INTERNAL_SECRET`. The engine enqueues the email in
its own transaction: its component declaration
(`erp_core.data.components`) lets it send to `queue.q_*` but never read
the queue archives, and only the worker consumes the queue.

## Idempotency and isolation notes

- The enqueue carries an idempotency key per email row, so a retried
  handler claim re-sends nothing twice; the row lock plus the
  `queued → failed → sent/dead` transitions keep attempts
  single-flight.
- every `notifications.notification` query binds the caller's `tenant_id`, and every inbox
  endpoint filters by the caller's user id — a user reads only
  their own rows, and foreign ids answer `404`.
- Template rendering is the strict `{{ dotted.name }}` substitution
  in `templates.py`: no expressions, no calls, HTML-escaped HTML
  body, per-value and total output caps. Treat any change there as
  security-sensitive and keep the adversarial cases in
  `modules/notifications/tests/test_notifications_templates.py` green.
