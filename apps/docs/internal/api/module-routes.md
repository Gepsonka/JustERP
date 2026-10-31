---
title: "Adding API routes to a module"
---

# Adding API routes to a module (`ARCHITECTURE.md` §10.6)

Modules can ship custom endpoints under `/api/v1/m/{module}/...` for what
the generic resource API does not cover (aggregations, reports, lookups).
Like hooks, services and controllers, routers are registered in code in the
module's `register` method — there is no manifest field to learn:

```python
from erp_core.modules.registration import Module, RegistrationContext

from my_module.reports import router


class MyModule(Module):
    name = "my_module"

    def register(self, ctx: RegistrationContext) -> None:
        ctx.routers.add(router, prefix="/reports", tags=("reports",))
```

`prefix` is `""` or a `/`-led path with no trailing slash, unique per
module; `tags` ride along into the tenant OpenAPI document. Registration
is frozen after load, in module dependency order, exactly like the other
registries.

## Writing a route

Declare only the grant. The mount supplies everything else:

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

## The guarantees

- **Context is not optional.** Every module router mounts with
  router-level dependencies — authentication and tenant resolution, the
  tenant-scoped engine transaction (RLS), the rate-limit buckets, and the
  enablement guard — so a route without them cannot be shipped.
- **Grants are the author's job.** Use
  `Depends(require_permission("<module>.<Entity>", "<right>"))` for the
  right the route needs; callers without it get `403`.
- **Record rules apply.** Row visibility uses the same record-rule
  compilation as the generic list endpoint (`_record_clause` in
  `erp_api/resource/compiled.py`): compile the caller's filter and `AND`
  it into the query, never aggregate first and filter later. The
  `crm` summary route (`GET /api/v1/m/crm/summary`, in
  `apps/api/src/erp_api/crm.py`) is the working example.
- **Disabled modules are invisible.** A request for a module the tenant
  has not enabled is a bare `404` (`{"detail": "Not Found"}`), identical
  to an unknown path — as is an unknown module name. The per-tenant
  enabled set is cached for a few seconds (`ENABLED_MODULES_TTL_SECONDS`
  in `erp_api/module_routers.py`); tests that flip module state call
  `clear_module_enabled_cache()`.
- **OpenAPI is per tenant.** Module routes appear in the tenant
  `GET /api/v1/openapi.json` only for tenants that enabled the module,
  tagged with the module name. The global `GET /openapi.json` never lists
  them.

## Testing a module route

See `apps/api/tests/test_module_routers.py`: allowed role gets `200`,
role without the grant gets `403`, tenant without the module and unknown
modules get `404`, counts never include another tenant's rows, the rate
limit applies, and the route shows in the enabling tenant's OpenAPI only.
Registry behaviour (ordering, freezing, duplicate prefixes) is covered in
`packages/erp-core/tests/test_modules_routers.py`.
