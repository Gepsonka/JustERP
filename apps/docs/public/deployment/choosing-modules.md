---
title: Choosing modules
sidebar_position: 2
---

Every module except `core` is optional. A distribution lists the modules it
wants in `justerp.deploy.yaml`; anything not listed is completely absent
from the shipped runtime images — not migrated, not loaded by the API or
the worker, not bundled into the web app, and absent from navigation,
OpenAPI, and sample data. (Docker builder stages still see the full
workspace so `uv`/`pnpm` can verify their lockfiles, but the builder is
discarded: the runtime stage copies exactly the listed modules.)

## The manifest is the source of truth

```yaml
# justerp.deploy.yaml
apiVersion: justerp/v1
kind: Distribution
name: core-only
modules:
  - name: core
    source: builtin
  - name: crm
    source: builtin
defaults:
  enabled_for_new_tenants: [core, crm]
```

`core` must always be listed. Dependencies resolve automatically: listing
`crm` pulls in `core` even when only `crm` is named.

## Overriding the manifest for one build

```bash
erp build --modules crm          # build with crm (plus its dependencies)
erp build --without crm          # build with everything except crm
erp dev --modules crm            # same selection for a local dev stack
```

Precedence is flags, then the manifest, then every listed module.
`--modules` and `--without` accept comma-separated names; an unknown name
fails with the list of known modules, and excluding a module that a
selected module needs fails with the dependency chain. `core` can never
be excluded.

## Per-tenant enablement is the second switch

The build decides what _can_ run; per-tenant enablement decides what _does_
run for one tenant, within what the build contains. A new tenant starts
with `defaults.enabled_for_new_tenants`, and tenant admins change it later
in the Apps UI or with `erp modules install` / `erp tenant create`.

## The core-only proof

`examples/core-only/justerp.deploy.yaml` lists only `core`. CI builds it
and runs `tools/ci/check_minimal_distribution.py`, which asserts the
generated Dockerfiles, frontend index, compose file, and Helm values
contain no non-`core` module. Booting the core-only stack stays a
documented local check: build it, start it against a scratch database,
confirm `/api/v1/meta/navigation` shows only core entries, then tear it
down — never against the shared database.
