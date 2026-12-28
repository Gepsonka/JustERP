---
title: Notifications
sidebar_position: 5
---

Notifications are created in code — `ctx.features.call("notifications.send", ...)`
in hooks, jobs and routers — and delivered to an in-app inbox plus,
optionally, email. The feature is the optional `notifications` module
(`standard` includes it; `minimal` has no bell, no inbox page and no
notification endpoints). A tenant that has not enabled the module sees
neither — both answer `404` exactly like an unknown path — while
comments and mentions keep working.

End users read the inbox behind the header bell (see
[Notifications](../modules/notifications.md)); this page covers what a
**Tenant Admin** manages: templates and the email channel.

## Templates

Templates live in the `notifications.NotificationTemplate` entity, so they get
the standard list/form UI, tenant isolation and audit for free. Each
template has a stable `template_key` (for example `comment_mentioned`),
a subject and body with `{{ placeholders }}`, an optional HTML body,
the channels it may use (any combination of `in_app` and `email`), and
an optional default link target.

The module ships three defaults: `comment_mentioned`, and two with the
placeholders `title` and `message` that other modules use: `admin_warning` to warn
administrators (missing [exchange rates](exchange-rates.md), for example) and
`file_ready` to say that a file somebody ordered is finished. A
tenant can override them (see [Customizing forms](customizing-forms.md)): enabling the module seeds
them via `on_install` (idempotent), and editing the subject or body text in
place keeps the key, so module code keeps resolving. Validation rejects
anything that is not one of the two channels, and template reads fall back
to the module default when a tenant has not customized that key.

Placeholders use a deliberately small language: `{{ name }}` and
dotted lookups such as `{{ comment.author_label }}`. There are no
conditionals, loops, function calls or file access, and the HTML body
is HTML-escaped — template text is tenant-editable, so anything
else would be server-side template injection. Unknown names render as
empty strings; a notification sent with an unknown template key is
rejected outright. Every template also sees `theme.*` — the tenant
brand colors (`{{ theme.colors.primary }}` and friends, see
[tenant themes](themes.md)) — for letterheads that match the screen.

## The email channel

Email delivery runs in the worker, never inline with the request: the
API stores the notification and queues one outbox row per recipient,
and the `notifications.send_email` job looks up the address and delivers
it with retries and backoff, also when the sign-in service, which knows the
addresses, is away for a while. Each outbox row carries a status — `queued`, `sent`,
`failed` (with a safe error message) or `dead` — and terminal rows are
pruned after the retention window (see the
[operator notes](/internal/api/notifications)).

Sending needs SMTP settings from the environment (never stored in the
database):

| Variable                       | Default             | Meaning                                                                  |
| ------------------------------ | ------------------- | ------------------------------------------------------------------------ |
| `JUSTERP_SMTP_HOST`            | `127.0.0.1`         | SMTP relay host; without a relay there, email fails                      |
| `JUSTERP_SMTP_PORT`            | `25`                | relay port (many relays want `587`)                                      |
| `JUSTERP_SMTP_USERNAME`        | —                   | login, if the relay needs one                                            |
| `JUSTERP_SMTP_PASSWORD`        | —                   | login secret, from the secrets manager, never git                        |
| `JUSTERP_SMTP_USE_STARTTLS`    | `true`              | upgrade with STARTTLS before authenticating                              |
| `JUSTERP_SMTP_FROM_ADDRESS`    | `justerp@localhost` | envelope sender and `From:` header; set your own, relays refuse this one |
| `JUSTERP_SMTP_TIMEOUT_SECONDS` | `30`                | per-attempt socket timeout                                               |

The sign-in service sends its mail through the same relay and reads the same
variables. Set host and port in any case: without a host it sends nothing, and its
default port is `587`.

Subjects and addresses are header-injection guarded (no newlines), a
single send call is capped at 100 recipients, and a user who
unticked the email preference is skipped before queueing — their
in-app row still lands.
