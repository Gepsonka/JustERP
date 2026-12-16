---
title: "The module SDK (backend API)"
sidebar_position: 2
---

# The module SDK (backend API)

A module backend talks to the engine through one stable API: the **module
SDK**, `erp_core.sdk`. It covers everything a module needs from the engine
that the public kernel modules (`erp_core.errors`, `erp_core.permissions`,
`erp_core.data`, `erp_core.hooks`, ...) do not already provide: reading and
writing documents through the single write path, the engine handle, the
registries, field validation, errors, the SQL building blocks for custom
aggregates and the HTTP helpers for module routes. The frontend has the same
boundary: module frontends import only `@justerp/engine` and `@justerp/ui`.

## The rules

- **Never import the API app.** Nothing under `modules/` (sources or tests)
  imports `erp_api`. The API app implements the SDK; its internals change
  with every engine refactor.
- **Never import a private kernel name.** `from erp_core.x import _name`
  and `erp_core.x._module` are internal, even when Python lets you.
- **Test helpers stay in tests.** `erp_core.testing` (the in-memory double,
  `create_app`) is for `modules/<name>/tests` only, never module sources.
- **Never provide the backend.** The `erp.sdk` entry-point group belongs
  to the engine (`erp-api`). A module that declares it is refused at
  install and build time, and the API and the worker refuse to start when
  any other distribution declares it.
- **Pin the SDK version.** `erp_core.sdk.SDK_VERSION` follows semantic
  versioning: a minor release only adds names, a breaking change is a new
  major version with a migration note. A module in its own repository can
  rely on everything listed on this page.

CI enforces the import rules: `tools/ci/check_module_imports.py` scans
every Python file under `modules/` and fails the build on an `erp_api`
import (also through `importlib.import_module`, `__import__`,
`pytest.importorskip` and `pkgutil.resolve_name`), a private `erp_core`
name (imported, or as an attribute such as `sdk.backend._x`), or
`erp_core.testing` in module sources. It is a lint for honest code, not a
sandbox: in-process modules are trusted code. Run it locally with:

```bash
uv run python tools/ci/check_module_imports.py
```

## The engine handle

Every document operation takes an `EngineHandle`: the request transaction,
the frozen registries and the acting user. A module route builds it from the
request context, the transaction and the registries dependency
(`RegistriesContext`), then calls the SDK. A complete router module:

```python
from typing import Annotated, Any
from uuid import UUID

from erp_core.deps import RequestContext, TransactionContext
from erp_core.permissions import require_permission
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries, read_document
from fastapi import APIRouter, Depends

QUALITY_CHECK = "quality.QualityCheck"

RegistriesContext = Annotated[EngineRegistries, Depends(get_engine_registries)]
router = APIRouter()


def _engine(
    ctx: RequestContext, tx: TransactionContext, registries: EngineRegistries
) -> EngineHandle:
    """The engine handle for one module request: tenant, user and roles from the session."""
    return EngineHandle(
        tx=tx,
        registries=registries,
        tenant_id=UUID(ctx.tenant_id),
        user_id=UUID(ctx.user_id),
        roles=tuple(ctx.roles),
    )


@router.get("/checks/{check_id}", operation_id="quality_check_read")
async def read_check(
    check_id: UUID,
    ctx: Annotated[RequestContext, Depends(require_permission(QUALITY_CHECK, "read"))],
    tx: TransactionContext,
    registries: RegistriesContext,
) -> dict[str, Any]:
    """One quality check, read through the single read path (404 when hidden)."""
    return await read_document(_engine(ctx, tx, registries), QUALITY_CHECK, check_id)
```

`engine.tx.connection` is the tenant-scoped connection
([tenant scoping](./index.md#tenant-scoping-required)), `engine.features`
the [feature view](./features.md) and `engine.services` the service
registry. Worker jobs build the same handle from the job's transaction and
`await build_engine_registries()`.

## Surface

### Documents (`erp_core.sdk`)

Every operation runs as the handle's user in the handle's tenant, through
the same path as the generic resource API: role grants, record rules,
field permissions, hooks and controllers, validation, naming, the audit
trail and the outbox all apply. Documents are JSON-ready dicts (UUIDs,
decimals and dates as strings).

| Function                                                                                             | What it does                                                                              |
| ---------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `read_document(engine, entity, id, *, fields=None)`                                                  | One visible document; `NotFound` when absent, another tenant's or hidden by a record rule |
| `list_documents(engine, entity, *, filters=None, fields=None, order_by=None, limit=20, cursor=None)` | One keyset page `{"items": [...], "next_cursor": ...}`; `filters` is the JSON filter DSL  |
| `create_document(engine, entity, values)`                                                            | Create through the full write lifecycle; returns the stored document                      |
| `patch_document(engine, entity, id, body)`                                                           | Update; `body["version"]` is the optimistic lock (`ConflictError` when stale)             |
| `submit_document(engine, entity, id, body)` / `cancel_document(...)`                                 | Lifecycle transitions; `body` carries `version`                                           |

### Permissions and validation (`erp_core.sdk`)

| Function                                                                   | What it does                                                                                   |
| -------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| `ensure_document_right(engine, entity, right, document)`                   | `PermissionDenied` unless the caller holds `right` on this stored document (owner-only grants) |
| `validate_document(engine, entity, values)`                                | Create-time validation without writing (types, links, `before_validate`/`validate` hooks)      |
| `permission_bundle(engine, entity)`                                        | The caller's effective grants, for `erp_core.permissions.can` / `writable_fields`              |
| `ensure_any_grant(bundle, *, engine, entity_key, right, document_id=None)` | Raise unless some role grants `right` (`NotFound` for a hidden document)                       |
| `field_levels(compiled)`                                                   | `(field, permlevel)` pairs for the field-permission helpers                                    |
| `reject_singleton_resource(engine, entity)`                                | Refuse generic access to a singleton (settings) entity                                         |

### Registries and errors (`erp_core.sdk`)

`EngineRegistries`, `get_engine_registries` (a FastAPI dependency),
`build_engine_registries`, `HookRegistry`, `HookContext`, `ServiceRegistry`,
`FeaturesView`, `EngineTransaction`, `TenantConnection`, and `errors`
(`erp_core.errors`: raise `ValidationError`, `NotFound`, `ConflictError`,
`PermissionDenied`; the API maps each to its problem response).

### SQL building blocks (`erp_core.sdk.query`)

For aggregates, dashboards and report builders that compose their own
`SELECT` on `tx.connection`. They keep such a query inside the engine's
rules: identifiers come only from compiled metadata, values are bound, and
record rules and field permissions apply.

| Function                                                                                                                 | What it does                                                               |
| ------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------- |
| `read_spec(tx, tenant_id, entity)`                                                                                       | Compiled spec (`entity`, `spec`, `schema`, `table`) plus the `SELECT` list |
| `record_clause(engine, bundle, spec, entity, right, *, offset, ...)`                                                     | Record-rule `WHERE` fragment and values (`None` when unrestricted)         |
| `compile_list_filter(engine, *, bundle, grants, filters)`                                                                | The filter DSL compiled to SQL                                             |
| `resolve_sort(engine, *, bundle, grants, order_by)`                                                                      | `order_by` resolved to a sort plan (column or link subquery)               |
| `filter_fields(spec, *, table_alias=None)`                                                                               | Filterable fields for `erp_core.filters.compile_filter`                    |
| `readable_names(...)` / `strip_unreadable(document, *, readable)`                                                        | Field-permission projection                                                |
| `readable_standard_fields()`                                                                                             | Standard columns every document carries (`id`, `name`, `version`, ...)     |
| `split_table`, `qualified`, `check_identifier`, `offset_placeholders`, `row_to_document`                                 | Identifier and placeholder helpers                                         |
| `aggregate_sql`, `date_groups`, `link_labels`, `resolve_group_field`, `resolve_measure_field`, `text_label`, `OTHER_KEY` | Grouped-aggregate helpers (the reporting module's builder)                 |

### HTTP helpers (`erp_core.sdk.http`)

`json_body(request)` (the body as a JSON object, a 400 otherwise),
`problem_response(status, type, title, ...)` (an RFC 9457 problem body like
the engine's own) and `require_rate_limit` (the per-user rate limit, as
`APIRouter(dependencies=[Depends(require_rate_limit)])`).

## Testing without a database

`erp_core.testing` ships an in-memory implementation of the document
operations, so most module tests need neither Postgres nor the API app.
Write your business logic as a function that takes an `EngineHandle`
(the CRM module's `erp_crm.conversion` is the pattern), then:

```python
from uuid import UUID

import pytest
from erp_core import errors, sdk
from erp_core.testing import InMemoryDocuments, memory_engine


@pytest.fixture
def docs():
    with InMemoryDocuments(name_prefixes={"quality.QualityCheck": "QC"}).install() as backend:
        yield backend


async def test_checks_are_tenant_scoped(docs: InMemoryDocuments) -> None:
    tenant_a, tenant_b = memory_engine(), memory_engine()
    check = await sdk.create_document(tenant_a, "quality.QualityCheck", {"result": "pass"})

    with pytest.raises(errors.NotFound):
        await sdk.read_document(tenant_b, "quality.QualityCheck", UUID(check["id"]))
```

The double keeps documents per tenant (another tenant's id is `NotFound`),
assigns `id`, `name`, `version` and `docstatus`, and raises the engine's
errors with the engine's `code` and `params`: standard columns (`id`,
`name`, `docstatus`, `owner_id`, `created_*`, `modified_*`, ...) in a
create or patch body are refused as read-only, a stale `version` is a
`ConflictError` (`stale_version` on patch), a submitted document takes only
the fields you list in `allow_on_submit=`, and rights you switch off with
`docs.deny(entity, right)` are `PermissionDenied`. Documents are copied in
and out of its store, so mutating a returned dict changes nothing. It does **not** run metadata
validation, hooks, record rules, naming series, audit or the outbox, and
any database access (`tx.connection`, `erp_core.sdk.query`) raises
`NoDatabaseError`. Cover those with `db` integration tests, which take the
app from `erp_core.testing.create_app()` (and reset module enablement with
`clear_module_enabled_cache()`) instead of importing it. The module CI job
runs every test not marked `db` on each change, so unit tests on the double
are the fast feedback; run the `db` tests against a live stack
(`pytest -m db`).
