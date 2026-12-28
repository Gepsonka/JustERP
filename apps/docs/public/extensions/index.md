---
title: "Extension mechanisms"
sidebar_position: 3
---

# Extension mechanisms

How modules add behavior to the platform and to each other. Each mechanism
below gives the exact registration API, a minimal tested example, and its
limits. Mechanisms marked **partly implemented** work but have an
authoring gap — read the limit before depending on them.

| Mechanism                                                 | Extends                 | Registration                                     |
| --------------------------------------------------------- | ----------------------- | ------------------------------------------------ |
| [Lifecycle hooks](#lifecycle-hooks)                       | any entity              | `hook(entity, event, priority)`                  |
| [Controllers and mixins](#controllers-and-mixins)         | one entity              | `@controller` / `@extends`                       |
| [Services](#services)                                     | platform capability     | `provide(name, impl)` / `override(name, impl)`   |
| [Module routers](#module-routers)                         | HTTP API                | `ctx.routers.add(router)` → `/api/v1/m/{module}` |
| [Jobs and event handlers](#jobs-and-event-handlers)       | background work         | `@job` / `@scheduled` / `@on_event`              |
| [Entity and view patches](#entity-and-view-patches)       | other modules' metadata | SQL into `meta.patch` — **partly implemented**   |
| [Customization layers](#customization-layers)             | tenant data shape       | custom-fields API — **partly implemented**       |
| [Frontend slots and widgets](#frontend-slots-and-widgets) | UI                      | `slots`, `widgets` in `defineFrontendModule`     |
| Remote modules                                            | platform surface        | SDK manifest + webhooks — **not yet supported**  |
| Server scripts                                            | tenant logic            | sandbox — **not yet supported**                  |

Covered by `packages/erp-core/tests/test_hooks.py`,
`test_services.py`, `test_controllers.py`, `test_jobs.py`,
`test_events.py`, `test_patches.py`, `test_customization_layers.py`,
`test_modules_routers.py`, and `apps/api/tests/test_module_routers.py`.

## Lifecycle hooks

Run code around every document transition of any entity — yours or
another module's. Fourteen events: `before_validate`, `validate`,
`lock_sources`, `before_insert`, `after_insert`, `before_update`, `after_update`,
`before_delete`, `after_delete`, `before_transition`, `before_submit`,
`on_submit`, `before_cancel`, `on_cancel`. Lower `priority` runs first; hooks on the
same event chain until one raises, which blocks the transition. Hook functions are
async — the platform calls them as `await fn(doc, ctx)`.

```python
from erp_core.hooks import hook


@hook("crm.Customer", event="validate", priority=100)
async def upper_customer_name(doc: dict, ctx) -> None:
    """Normalize every customer name, whoever wrote it."""
    if doc.get("customer_name"):
        doc["customer_name"] = doc["customer_name"].strip()
```

Use `validate` for cross-field checks, `before_insert` /
`before_update` for normalization, `before_submit` for posting guards.
Keep hooks fast and side-effect free: they run inside the request
transaction. Queue background work with a job instead.

The decorator alone does not reach a running engine: register the
function from `Module.register` with `ctx.hooks.register`, and raise
`DomainError` (or `ValueError`, which becomes a 400) to block a
transition. See [Lifecycle hooks](lifecycle-hooks.md) for the
registration, the events and the rules.

## Controllers and mixins

One entity has one owner controller and any number of mixins. The owner
(`@controller`) implements `validate()` and `on_submit()` for its own
entity; mixins (`@extends`) from other modules add behavior without
replacing the owner — mixins run most-dependent-module first.

```python
from erp_core.controllers import controller, extends
from erp_core.errors import ValidationError


@controller("quality.QualityCheck")
class QualityCheckController:
    def __init__(self, doc: dict):
        self.doc = doc

    def validate(self) -> None:
        if self.doc.get("result") == "fail" and not self.doc.get("notes"):
            raise ValidationError("failed checks need notes")
```

As with hooks, register controllers and mixins from `Module.register`
with `ctx.controllers.register`; the decorators alone are not enough
(see [Controllers and mixins](controllers.md)).

`@computed(field)` on a method only marks it — nothing reads the marker
yet, so compute derived values in `before_validate` hooks or routers
(see [Not yet supported](../authoring/index.md#not-yet-supported)).

## Services

Named capabilities with one implementation. Your module provides a
service and other modules (or the platform) consume it; a dependent
module can override it. Overrides are checked at freeze time — providing
twice or overriding something unknown fails the install instead of
silently shadowing.

```python
# provider module
ctx.services.provide("quality.scoring", score_check)

# dependent module (optional_depends on quality)
ctx.services.override("quality.scoring", stricter_score_check)
```

Prefer services over import-time coupling: the consumer never imports
your package, so either side can be absent and installs stay order-safe.

## Module routers

Custom endpoints under `/api/v1/m/{module}` for anything the generic
resource API cannot express (aggregations, postings, integrations). Mount
with `ctx.routers.add(router)`; mounting applies auth, tenant, rate-limit
and enablement guards, so each route only declares its own grant with
`require_permission(entity, right)`:

```python
from erp_core.permissions import require_permission
from fastapi import APIRouter, Depends

router = APIRouter()


@router.get("/summary", operation_id="quality_check_summary")
async def quality_summary(
    ctx=Depends(require_permission("quality.QualityCheck", "read")),
    tx=...,
): ...
```

Covered by `apps/api/tests/test_module_routers.py`. Give every route an
explicit `operation_id` — the per-tenant OpenAPI document includes module
routes, and stable ids keep generated clients stable.

## Jobs and event handlers

Background work has three registration styles, all discovered from the
module backend:

```python
from erp_core.events import on_event
from erp_core.jobs import job, scheduled


@job("quality.export", queue="default", timeout=600, retries=3)
async def export_checks(ctx: object) -> None: ...


@scheduled("0 6 * * *", name="quality.nightly_reminder")
async def nightly_reminder(ctx: object) -> None: ...


@on_event("document.submitted", priority=100)
async def notify_on_submit(event: object, ctx: object) -> None: ...
```

- `@job` runs on demand (queues: `default`, `long`, `events`,
  `webhooks`).
- `long` is for jobs of many minutes. A tenant has one job of each name running
  there, and tenants take turns. Declare `bulk=True` for work nobody waits for at
  the screen: it leaves a place free for other jobs. Scheduled jobs are bulk.
- A job normally runs inside one database transaction (`ctx.connection`).
  A job that waits for another server declares `transaction=False`: it holds no
  connection and opens short transactions with
  `async with ctx.transaction() as tx`. What it committed stays when it fails
  later and is retried, so make it idempotent.
- `@scheduled` parses its cron expression at import time — a bad
  expression fails the install, not the night shift.
- In a [suspended company](../deployment/suspending-a-company.md) jobs and events
  wait and schedules are skipped. A schedule that only deletes what has expired
  says `while_suspended=True` and runs all the same.
- `@on_event` subscribes to outbox events (retries with backoff, so
  handlers must be idempotent).

Covered by `packages/erp-core/tests/test_jobs.py`,
`test_modules_job_loading.py` and `test_events.py`.

## Entity and view patches

Patches change another module's compiled metadata — add a field to a
core entity, insert a widget into another module's form, hide a view —
without forking it. The patch engine supports field operations (`add`,
`update`, `remove`-by-`deselect`, plus list mutations) and view
operations (`insert_before`, `insert_after`, `insert_into`, `move`,
`replace`, `hide`, `remove`, `set_props`), with tighten-only safety
rules for customizations.

A patch on a row entity (`is_child`) reaches the rows in every form that shows
them: a new field, a changed label, a stricter rule. The new field is in the
sheet of the row at once. The grid shows it when the form view does not choose
its columns, or when a view patch adds a `column` below the table field.

**Partly implemented.** The engine, schema (`schemas/patch.schema.json`)
and tests exist, but there is no module-YAML authoring path yet: today
patches are inserted into `meta.patch` with SQL and tracked in
`meta.patch_ledger`. Do not build a distribution that depends on shipped
patches until the YAML path lands — cross-module behavior belongs in
hooks, mixins, services and routers until then.

## Customization layers

Tenant admins reshape entities without code: custom fields, renamed
labels, per-role layouts. Customizations layer over module metadata at
compile time and can only tighten (never widen grants or validation).
They are managed through the custom-fields endpoints
(`/api/v1/meta/{entity}/custom-fields`) and the per-tenant OpenAPI
document carries them.

**Partly implemented** from a module author's perspective: the runtime
layering and APIs are complete and tested
(`test_customization_layers.py`, `apps/api/tests/test_customization.py`),
but modules cannot ship default customizations yet — your YAML is the
base layer, tenants customize on top.

## Frontend slots and widgets

UI extension points, registered in `defineFrontendModule` (see the
[frontend API](../frontend/index.md)): `widgets` replace the editor for
an `Entity.field`, `slots` inject components into named regions of
another module's views (`{entity}.form.actions|notices|footer`,
`{entity}.list.toolbar|row_actions`), on the start page
(`app.dashboard.widgets`) or in the shell (`app.header.actions`,
`app.mobile.tabs`), and `routes` add pages. Duplicate or unknown registrations fail at startup with a
naming error, so conflicts surface in CI — covered by
`packages/engine-web/tests/registry.test.tsx`.
