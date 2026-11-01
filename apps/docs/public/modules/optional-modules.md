---
title: "Optional modules: rules for authors"
sidebar_position: 3
---

There is no required module: the kernel is always present (§9.11) and every other module — including
first-party ones like CRM — must work when any other optional module is
absent from the distribution. Follow these rules so a deployer can drop
your module (or its neighbours) without breaking the build.

## Declare everything, assume nothing

- List every module you need under `depends:` in `module.yaml`. Never
  import, query, link to, or patch an entity of a module you do not
  depend on.
- The platform packages (`erp-core`, `apps/api`, `apps/worker`,
  `apps/web`) never import a business module, and platform tests use
  scratch entities instead of yours. Do not rely on the platform — or on
  any test — loading another optional module for you.

## No back doors

A module reaches another module only through its declared dependencies:
entities, services, hooks, and slots. There is no side channel — no
optional import that silently changes behaviour, no shared table without
a declared dependency, no frontend code that assumes another module's
routes or navigation entries exist.

## Glue between two optional modules lives in a bridge module

When A wants to extend B but neither may depend on the other, put the
glue in its own bridge module with `auto_install` triggers on both:

```yaml
# modules/crm_sales/module.yaml
name: crm_sales
depends: [crm, sales]
auto_install: [crm, sales]
```

The bridge installs itself when all its triggers are enabled for the
tenant, and stays out of the way otherwise. Neither app knows the other
exists.

## `auto_install` is for bridges only

Do not set `auto_install` on an app module to pull in other modules.
`auto_install: true` means "install me when all my dependencies are
enabled"; a list means "install me when all these trigger modules are
enabled". Apps are enabled by tenant admins, never smuggled in.

## Test your module alone

Run your module's tests in a distribution that contains only the kernel plus
your module and its declared dependencies:

```bash
erp build --manifest examples/minimal/justerp.deploy.yaml --modules mymodule
```

Write tests against your own entities and fixtures. If a test needs
another module's entity, that module belongs in your `depends:` — or the
test belongs in the bridge module.

## Example: depending on master data

Master data (currencies, units, countries) is the one optional module
many apps want but none may require — a build without it must still
work. Declare an _optional_ dependency and degrade when it is absent:

```yaml
# modules/sales/module.yaml
optional_depends: [masterdata >=0.1]
```

```python
from erp_core.services import UnknownServiceError

try:
    currency = services.get("masterdata.currency")
except UnknownServiceError:
    currency = None  # no masterdata in this build: skip conversion
```

See [Master data](masterdata.md) ("For module developers") for the
service names, the error hierarchy, and the fixture seeding tests use.
