---
title: Choosing a distribution
sidebar_position: 2
---

A distribution is the set of modules built into one deployment
(ARCHITECTURE.md §9.13). Named distributions live in
`distributions/<name>.yaml` and are selected with `--distribution`:
`minimal` (the kernel only), `standard` (the kernel plus the first-party
optional modules every business deployment wants: master data, exchange
rates, label printing, webhooks,
import/export and configuration as code — notifications joins it as it is
extracted into a module), `crm` (`standard` plus CRM), and `accounting`
(the kernel plus reference data and accounting: masterdata, the chart
of accounts, general ledger, journal entries and fiscal years, the
sales and purchase invoices that post to them, payments with bank
reconciliation, and the optional Hungary VAT country pack).
A deployment's
`justerp.deploy.yaml` can `extends:` a named distribution and then add
`modules:`, and every command also accepts an explicit list.

Anything not listed is completely absent from the shipped runtime images
— not fetched, not installed, not migrated, not loaded by the API or the
worker, not bundled into the web app, and absent from navigation,
OpenAPI, and sample data. (Docker builder stages still see the full
workspace so `uv`/`pnpm` can verify their lockfiles, but the builder is
discarded: the runtime stage copies exactly the selected modules.)

The same strict absence applies to dependencies: a module's
third-party Python requirements (`pyproject.toml` `dependencies`) and
Debian system libraries (`module.yaml` `system_dependencies`) install for
the selected modules only. A kernel-only image has no `jinja2` or WeasyPrint
beyond the kernel's own needs; selecting `printing` adds exactly its pins
(recorded in `justerp.lock`) plus `libpango` via `apt-get install`. The
license check covers every locked requirement.

## Named distributions

```yaml
# distributions/crm.yaml
apiVersion: justerp/v1
kind: Distribution
name: crm
extends: standard
platform: ">=0.1,<0.2"
modules:
  - name: crm
    source: builtin
```

`minimal` lists no modules: the kernel (`core`) is never listed, it is
always included. `standard` lists only the optional facilities that exist
in `modules/` today (the file carries the intended members in a comment
until the extractions land); a named entry that is missing from the
checkout warns and is skipped (`--strict` fails instead). `extends:` can
chain (`crm` extends `standard`); a cycle is an error naming the chain.

List what is available:

```bash
erp distributions list              # minimal, standard, crm, compliance with members
erp distributions show standard     # direct members
erp distributions show crm --resolved  # full list with the reason each entry is included

`compliance` extends `standard` with the tenant export and
anonymization module (see [Compliance](../modules/compliance.md)).
```

`--resolved` prints one line per module: `named distribution 'x'`,
`deploy manifest`, `--modules flag`, `dependency of 'y'`, or
`bridge (triggers: ...)` (ARCH 9.11).

## The deploy file extends a distribution and adds modules

```yaml
# justerp.deploy.yaml
apiVersion: justerp/v1
kind: Distribution
name: acme
version: 0.1.0
platform: ">=0.1,<0.2"
extends: standard
modules:
  - name: crm
    source: builtin
defaults:
  enabled_for_new_tenants: [crm]
```

`extends:` names one base distribution; `--distribution` on the command
line names the same thing for one build. Naming different bases in both
places is an error. The deploy file's own `modules:` use the same entry
shape as a distribution (a plain name means `builtin`), and may be empty
when the base is enough. `core` is never listed: it is implicit, and a
legacy explicit entry is accepted with a warning in the lock origins.

## Explicit module lists

```bash
erp build --distribution minimal
erp build --distribution standard --modules crm --without webhooks
erp dev --distribution crm --modules quality --without legacy
```

`--modules` and `--without` accept comma-separated names and are
repeatable. Resolution order is the named distribution, then the deploy
file's `modules:`, then `--modules`, then `--without`; dependencies and
auto-install bridges are added last. The rules are errors with clear
messages:

- an unknown `--modules` name fails listing the known modules;
- `--without` an absent module warns and skips (a no-op);
- naming the same module in `--modules` and `--without` fails;
- excluding a module that a kept module hard-depends on fails naming
  both and the dependency chain;
- the same module with different sources in the base and the overlay fails.

`core` can never be excluded. `erp dev --distribution` selects what a
development stack loads; without a distribution it loads every available
module (plus flags).

## The lock file records where each module came from

`justerp.lock` pins the resolved set plus `base_distribution` and an
`origins` map (`named distribution 'standard'`, `deploy manifest`,
`--modules flag`, `dependency of 'crm'`, `bridge (...)`,
`kernel (always included)`). Two builds with different selections have
different locks:

```bash
erp build --distribution minimal --lock /tmp/minimal.lock
erp build --distribution standard --modules crm --without webhooks --lock /tmp/with-crm.lock
```

## Per-tenant enablement is the second switch

The build decides what _can_ run; per-tenant enablement decides what _does_
run for one tenant, within what the build contains. A new tenant starts
with `defaults.enabled_for_new_tenants`, and tenant admins change it later
in the Apps UI or with `erp modules install` / `erp tenant create`.

## The minimal and standard proofs

CI builds `minimal` (replacing the old core-only job) and `standard`
offline and runs `tools/ci/check_minimal_distribution.py --distribution <name>`:
for `minimal` it asserts no non-`core` content exists; for `standard` it
asserts only the listed modules do. Booting either stack stays a
documented local check: build it, start it against a scratch database,
confirm `/api/v1/meta/navigation` shows only the expected entries, then
tear it down — never against the shared database.
