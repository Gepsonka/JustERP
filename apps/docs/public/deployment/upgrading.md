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

## Localization and base-currency upgrade notes (issue #64)

Upgrading from the version before this release applies two settings-data
migrations:

- Platform migration `0067` makes Tax Settings store “no explicit
  provider” as an empty value. Its back-fill clears `simple` rows whose
  `created_at` equals `modified_at` (the lazy auto-created row). The
  heuristic cannot recognize an explicit **first** save of `simple` with
  no later edit, so such a row also becomes empty and starts using its
  country pack’s suggested provider. This limitation is documented on the
  column and checked by pgTAP `052`.
- Invoicing migration `0005` gives Invoice Settings the same meaning for
  `base_currency`: empty means “no explicit choice”, and the effective
  base is explicit setting > enabled country pack > USD. The migration
  clears untouched auto-created `USD` rows. Existing drafts keep their
  stored base snapshot until their currency/posting date changes or the
  effective tenant base changes; at that point the exchange rate is
  re-resolved from Currency Rates instead of keeping a stale rate of 1.

After the upgrade, run `erp modules upgrade --all` so the invoicing
migration and metadata sync are applied before editing drafts.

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

## Backups

JustERP stores everything in Postgres (business tables, metadata, the
`audit.change_log`), in two databases: the main one and the identity
database (`<main>_identity`) holding the auth sidecar's identities,
sessions and signing keys. Back up and restore both together. There is no built-in
backup command: back up Postgres with your provider's tools, and always verify you can restore before an upgrade.
