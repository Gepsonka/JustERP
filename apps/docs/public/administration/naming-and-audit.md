---
title: Record names and history
sidebar_position: 4
---

## Record names

Every record gets its name automatically from a **naming series** declared
by its module — you never type an id. Customers are numbered
`CUST-00001`, `CUST-00002`, and so on. Names are allocated from a
per-tenant counter, so two people creating records at the same time never
receive the same name; a yearly or monthly series restarts at 1 when the
period changes, which means numbers can have gaps. A save that fails late,
for example because a value is already in use, can also burn a number — gaps are normal and names are never reused.

## History and audit

The [Activity panel](../working-with-documents.md#the-activity-panel) on
each record is the history surface: creation, every update, and comments,
with who acted and when.

Underneath, every write to a business table leaves exactly one row in the
`audit.change_log` table, in the same transaction — a rolled-back write
leaves nothing, and a no-op update leaves nothing. Each row records the
actor, the tenant, and a JSON diff of the changed fields. Permission and
membership changes are audited the same way, and so are
[service accounts](service-accounts.md), their scopes and their secrets
(never the secret itself). The log is a platform-owner
surface (queried in Postgres); there is no admin UI for it yet.
