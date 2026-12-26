---
title: Upgrading
sidebar_position: 4
---

Module code upgrades are platform-wide; every tenant on the deployment gets
them. Enabling the upgraded (or newly added) module for a tenant is
separate — see [Managing modules](../administration/modules.md).

## Upgrade path

Apply new migrations and re-sync metadata (a no-op when nothing changed):

```bash
erp modules install --all          # first install: every module in dependency order
erp modules upgrade --all          # later: only what changed, same order
erp modules upgrade crm            # one module
```

Both commands take `--database-url` (or `DATABASE_URL`, the application role that owns the database).
In a compose deployment run the database upgrade with the generated
`migrate` service — never against a shared database:

```bash
docker compose run --rm migrate
```

The same operations are available as background jobs with progress over
the [platform API](platform-api.md) (`POST
/api/v1/platform/modules/{name}/install|upgrade`, then poll
`GET /api/v1/platform/jobs/{id}`) — use the CLI when the API is down,
the API when scripting.

## Verify metadata after an upgrade

Compile every installed entity for every tenant; the command exits non-zero
on failure, so it fits in CI:

```bash
erp metadata compile --check
```

A tenant customization that targets something an upgrade removed does not
fail the compile — it is skipped with a warning. List those orphans so an
admin can fix or delete them:

```bash
erp metadata orphans
```

An upgrade can also change an approval workflow while documents exist. List
the documents whose lifecycle state does not match their workflow state; the
command only reads, and exits non-zero if there are any:

```bash
erp metadata workflow-states
```

## Backups

JustERP stores everything in Postgres (business tables, metadata, the
`audit.change_log`), in two databases: the main one and the identity
database (`<main>_identity`) holding the auth sidecar's identities,
sessions and signing keys. Back up and restore both together. There is no built-in
backup command: back up Postgres with your provider's tools, and always verify you can restore before an upgrade.
