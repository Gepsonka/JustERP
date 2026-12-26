---
title: "Adding API routes to a module"
---

# Adding API routes to a module (`ARCHITECTURE.md` §10.6)

Modules can ship custom endpoints under `/api/v1/m/{module}/...` for what
the generic resource API does not cover (aggregations, reports, lookups).
A route is ordinary Python in the module's own package; the platform
discovers it through entry points and mounts it with the shared context.

## Author steps

**1. Ship a Python package.** The module is a standard package with an
`erp.modules` entry point (`ARCHITECTURE.md` §9.3), so installing it is
`pip install` plus `erp modules install`:

```toml
# modules/crm/pyproject.toml
[project]
name = "justerp-module-crm"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = []  # runs inside the platform venv, which provides erp-core

[project.entry-points."erp.modules"]
crm = "erp_crm:module"
```

```python
# modules/crm/src/erp_crm/__init__.py
from erp_core.modules.registration import Module, RegistrationContext

from erp_crm.api import router


class CrmModule(Module):
    name = "crm"

    def register(self, ctx: RegistrationContext) -> None:
        ctx.routers.add(router)


module = CrmModule()
```

Declare the package in the manifest so image builds know the module has
a backend (`tools/erp-cli` installs the package into the backend image
only when the distribution lists the module):

```yaml
# modules/crm/module.yaml
name: crm
python_package: erp_crm
```

**2. Register the router.** Like hooks, services and controllers, routers
are collected in the module's `register` method — there is no manifest
field to learn for the routes themselves. `prefix` is `""` or a `/`-led
path with no trailing slash, unique per module; `tags` ride along into
the tenant OpenAPI document. Registration is frozen after load, in module
dependency order, exactly like the other registries. Duplicate
`(module, prefix)` pairs are rejected.

**2b. Declare a stable prefix (optional).** By default the router serves
under `/api/v1/m/{module}/`. A module that needs a stable top-level path
declares it in the manifest (`ARCHITECTURE.md` §9.11):

```yaml
# modules/webhooks/module.yaml
api_prefix: /api/v1/webhooks
```

The router then serves under both mounts, with the same guards. Every
declared prefix is validated at build time (`erp build`), at registry
load, at router mount, and before any runtime enable or install —
against the reserved `/api/v1/m/...` namespace, every kernel route, and
every other module's prefix, in both containment directions. A collision
names both owners and fails the build (or refuses the enable/install
with `409` before changing anything). See
`packages/erp-core/src/erp_core/modules/api_prefixes.py`.

**3. Declare only the grant.** The mount supplies everything else:

```python
from typing import Annotated

from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends

router = APIRouter()


@router.get("/stock-balance/{item_id}", operation_id="inventory_stock_balance")
async def stock_balance(
    item_id: str,
    ctx: Annotated[RequestContext, Depends(require_permission("inventory.Item", "read"))],
    tx: TransactionContext,
) -> dict[str, object]: ...
```

## Worked example: `GET /api/v1/m/crm/summary`

The `crm` summary route (`modules/crm/src/erp_crm/api.py`) counts visible
customers per status for the caller. The `read` grant is enforced by
`require_permission("crm.Customer", "read")`; row visibility uses the same
record-rule compilation as the generic list endpoint (the
`erp_core.sdk.query.record_clause` path: compile the caller's
filter and `AND` it
into the query before aggregating, never aggregate first and filter
later), so hidden rows never reach the counts. Tenant scoping comes from
the `tenant_id` filter bound on the tenant-scoped connection
(`tx.connection`); the database does not filter by tenant.

## The guarantees

- **Context is not optional.** Every module router mounts with
  router-level dependencies — authentication and tenant resolution, the
  tenant-scoped engine transaction (`tx.connection`), the rate-limit buckets, and the
  enablement guard — so a route without them cannot be shipped.
- **The response starts after the commit.** `TransactionContext` ends when
  the endpoint returns, so a failed commit is an error response and never
  a success (`ARCHITECTURE.md` §11). Take the transaction only through
  that alias, give your own `yield` dependencies
  `Depends(..., scope="function")`, and do not stream a body or run a
  background task on the transaction:
  `apps/api/tests/test_dependency_scope.py` fails otherwise, also for a
  change that only touches a module. A database error you catch needs a
  savepoint around its statement, or the commit fails.
- **Grants are the author's job.** Use
  `Depends(require_permission("<module>.<Entity>", "<right>"))` for the
  right the route needs; callers without it get `403`.
- **Disabled modules are invisible.** A request for a module the tenant
  has not enabled is a bare `404` (`{"detail": "Not Found"}`), identical
  to an unknown path — as is an unknown module name. The per-tenant
  enabled set is cached for a few seconds (`ENABLED_MODULES_TTL_SECONDS`
  in `erp_api/module_routers.py`); tests that flip module state call
  `clear_module_enabled_cache()`.
- **OpenAPI is per tenant and per module.** Module routes appear in the
  tenant `GET /api/v1/openapi.json` only for tenants that enabled the
  module, tagged with the module name. The in-schema mounts (every stable
  `api_prefix`) are also covered by the static contract: each module with
  routes owns `apps/api/openapi/modules/<name>.json`, versioned by its
  manifest `version`, while `kernel.v1.json` stays module-free —
  excluding a module changes neither the kernel snapshot nor the kernel
  version. The `openapi-contract` CI gate runs once per target; see the
  _OpenAPI contract_ contributor page.
- **The platform holds no business module code** (`ARCHITECTURE.md`
  §9.11). Discovery is entry points plus the manifest — nothing else.
  No package under `apps/`, `packages/` or `tools/` imports, depends on,
  or special-cases a business module; verify with
  `grep -rni crm apps/api/src apps/worker/src packages/*/src tools/*/src`
  (documentation examples excepted). A distribution without `crm`
  installs nothing of it: no code, no routes, no OpenAPI paths — proven
  per distribution by `tools/ci/check_minimal_distribution.py`, which
  derives the module list from the repo instead of hardcoding names.

## The module SDK (`erp_core.sdk`)

Module code reaches the engine only through the module SDK (issue #347;
the author-facing reference is the public _The module SDK_ page). The
documents, permissions, validation, SQL building blocks
(`erp_core.sdk.query`, which replaced the former report-execution seam of
issue #294) and HTTP helpers (`erp_core.sdk.http`) are thin wrappers over
an `EngineBackend` that the API app implements in `erp_api/sdk_backend.py`
and advertises as the `erp.sdk:engine` entry point; `erp.sdk:host` gives
module integration tests the app (`erp_core.testing.create_app`). The
kernel therefore never imports `erp_api`, and the worker and CLI reach the
same implementation through the entry point. `create_app` and the
worker's `run` resolve it at startup, so a missing, duplicate or foreign
backend stops the process; only the `erp-api` distribution may declare the
`erp.sdk` group (`erp_core.sdk.backend.select_entry_point`), and module
installs and builds refuse a module `pyproject.toml` that declares it
(`erp_core.modules.pydeps.read_module_requirements`). `EngineHandle`
(`erp_core.engine`) and the engine registries (`erp_core.registries`) are
kernel types.

Stability promise: `erp_core.sdk.SDK_VERSION` is semver. The engine's
internals behind the adapter may change at any time; the SDK's names keep
their signatures and semantics, and a breaking change is a major version
with a migration note. When you add an engine capability modules need,
add it to the `EngineBackend` protocol, the adapter and the SDK wrapper
together (mypy checks the adapter's conformance), and document it on the
public page. `tools/ci/check_module_imports.py` (CI job `tenant-sql`)
fails on any `erp_api` import or private `erp_core` name under `modules/`.

## Testing a module route

Prove the guarantees with a scratch module defined in the test itself
(`apps/api/tests/test_module_routers.py` registers a `probe` module
through the real registry and asserts `200` with a grant, `403` without,
`404` for a tenant without the module and for unknown modules,
cross-tenant isolation, the rate limit, per-tenant OpenAPI inclusion and
exclusion, and the mount dependencies). Registry behaviour (ordering, freezing, duplicate prefixes, prefix
collisions) is covered in
`packages/erp-core/tests/test_modules_routers.py` and
`packages/erp-core/tests/api_prefix_collision_test.py`.

The module's own route gets its own tests inside the module
(`modules/crm/tests/test_crm_api.py` exercises the real installed
package end to end). Mark database tests `pytest.mark.db`: the module CI
job runs `pytest -m "not db"` (no database there) and the database test
jobs run them.
