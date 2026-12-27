---
title: Lifecycle hooks
sidebar_position: 1
---

A hook lets your module react to another module's entity without touching
its controller — award loyalty points when an invoice is submitted, block
a bad order before it is written. Hooks run **inside the document's
transaction**: raising an error rolls everything back.

## Register from `Module.register`

The production path is `ctx.hooks.register` inside your module's
`register` method. The registration names your module automatically, so
the engine can order hooks by module dependency and check that your
module declares the dependency.

```python
# erp_loyalty/__init__.py
from erp_core.modules import Module
from erp_loyalty import hooks


class LoyaltyModule(Module):
    name = "loyalty"

    def register(self, ctx):
        ctx.hooks.register("sales.SalesOrder", "validate", hooks.block_low_tier_large_orders)
        ctx.hooks.register(
            "sales.SalesInvoice",
            "on_submit",
            hooks.award_points,
            priority=50,  # lower runs first; ties break by module dependency order
        )
```

```python
# erp_loyalty/hooks.py
from erp_core.errors import ValidationError


async def block_low_tier_large_orders(doc, ctx):
    customer = await ctx.get("crm.Customer", doc.customer)
    if customer.loyalty_tier == "Bronze" and doc.grand_total > 50_000:
        raise ValidationError("Bronze customers need approval above 50,000.")


async def award_points(doc, ctx):
    points = int(doc.grand_total // 100)
    await ctx.insert(
        "loyalty.PointEntry",
        {"customer": doc.customer, "points": points, "source": doc.name},
    )
```

Your module must list the owner in `depends:` in `module.yaml`
(`depends: [sales]` above) — otherwise startup fails with a dependency
error naming your hook.

## Events

In lifecycle order for a create plus submit (update, cancel and delete
follow the same before → main → after pattern for their own pairs):

```
before_validate -> validate -> lock_sources -> before_insert -> [INSERT] -> after_insert
before_transition (every workflow step, before its condition)
before_submit -> on_submit
before_cancel -> on_cancel
before_update -> [UPDATE] -> after_update
before_delete -> [DELETE] -> after_delete
```

`before_transition` (since SDK 1.9.0) refuses a workflow step with a message
of your own. Its `doc` is not the document but the step: `transition`,
`from_state`, `to_state` and the `docstatus` afterwards; `ctx.document_id` is
the document. It runs before the document is locked, so do not write or emit
there, and repeat a check that must hold at the moment of the submit in
`before_submit`.

## Defaults for new documents

A `before_insert` hook runs for every new document: a create, a conversion,
an import and an **amendment**. `doc` is the document as it will be stored,
without its server-managed (`read_only`) fields, and may already hold a
field's metadata default.

A default may fill only a field that is not in `ctx.provided_fields`: the
fields the new document already has a value for. On a create these are the
ones the request sent; on an amendment, the ones copied from the original,
child tables with rows included.

```python
async def default_cost_center(doc, ctx):
    if "cost_center" not in ctx.provided_fields:
        doc["cost_center"] = "HQ"
```

On an amendment `ctx.amended_from` is the header of the cancelled original
(`None` otherwise). Test it when a copied value must be treated unlike an
entered one, and read it for what is not copied: server-managed fields.
Reset a writable field that must start over, such as a status your hooks
maintain, on every new document.

## Emptied or not sent

An API client empties a field by sending `null`. In `doc` that looks the same as
a field that was empty before, so ask `ctx.emptied_fields` (since SDK 1.13.0):
the fields this create or update empties.

| The request      | `doc["note"]`                            | in `ctx.emptied_fields` |
| ---------------- | ---------------------------------------- | ----------------------- |
| sends a value    | the value                                | no                      |
| sends `null`     | `None`                                   | yes                     |
| does not send it | the stored value; on create, the default | no                      |

```python
async def latest_rate(doc, ctx):
    if "exchange_rate" in ctx.emptied_fields:
        doc["exchange_rate"] = await quote(ctx, doc["currency_code"])
```

- Respect the choice: leave an emptied field alone unless filling it is what
  your documentation promises.
- Fill it in `before_validate`, so that `validate` hooks see the result.
- Expect `None` in `validate` and `before_*` hooks, also for a field that needs
  a value. The engine refuses the document only after them, because a hook may
  still fill the field. Required fields are refused before any hook runs.
- Fields and cells of a child row are not listed; compare the rows.

`ctx.sent_fields` (since SDK 1.19.0) has every field the request names, changed
or not. A form sends back what it shows, while an API client may send one field
only. Use it when your hook replaces values that belong together: an invoice that
gets another customer drops the old address unless the request names it.

Webhooks and [remote modules](../remote-modules/index.md) get the same
distinction from the `updated` event: `values` holds an emptied field as `null`
and leaves out a field that was not sent.

## Locks before a new document

A new document takes its number right before the insert, after
`before_insert`: earlier hooks see no `name` on a create, and one that sets
it is refused with an error. A
[gap-free](../authoring/definition.md) number locks its series until the
commit. If an `after_insert` hook then waits for a row that another create
holds, while that create waits for the number, neither can go on, and
Postgres cancels one of them.

So lock the rows a new document depends on in `lock_sources` (since SDK
1.15.0). Its own rows are not stored yet at that point, but `ctx.new_rows` has
read-only copies of them by table field:

```python
async def lock_orders(doc, ctx):
    rows = ctx.new_rows.get("lines", ())
    lines = {row["order_line"] for row in rows if row.get("order_line")}
    await lock_order_lines(ctx, sorted(lines))
```

A request may create several documents, such as a bulk create or an import. The
hook then runs once more before the first of them, with the rows of all of
them, and the engine locks all their gap-free series right after it. Otherwise
the second document would wait for a row while the first one's number is locked.
Therefore:

- `doc` is always `None`. Only lock; change, check or refuse nothing here.
- Lock in one fixed order, for example by id, and rows of several tables always
  table by table.
- A document may still be refused after the hook ran, and its links may not be
  checked yet.

An amendment needs no number from the series: its name is the original's with a
suffix. The hook does not run for it, and `ctx.new_rows` is empty.

A module route that creates several documents of one entity calls
`lock_new_documents(engine, entity, documents)` from `erp_core.sdk` before the
first `create_document`, with the same values.

## Rules

- Raise `DomainError` (usually `ValidationError`) to reject a document.
  A bare `ValueError` is treated the same way — it returns the `400`
  `validation_error` shape carrying your message — so a typo cannot
  silently become a `500`. Anything else (`TypeError`, `KeyError`,
  `RuntimeError`, …) still escapes as a `500`.
- Keep hooks fast (target under 50 ms). Anything slow belongs in an
  async event handler.
- `ctx.sudo()` needs a non-blank `reason`: the escalation is audited.

## The global `@hook` decorator is not the production path

`@hook("sales.SalesOrder", "validate")` registers into a global
registry used by tests and examples — it does **not** reach the engine
on its own. A module that decorates a hook but never calls
`ctx.hooks.register` installs fine and the hook silently never runs
(the invalid document is created with `201` instead of rejected with
`400`).

Since this trap is silent, the engine reports it at startup: when the
registries freeze, every globally decorated function that never reached
the engine is logged once at `WARNING` with its qualified name and
module, telling you to register it from `Module.register`.

To fail startup instead of warning, set `STRICT_GLOBAL_DECORATORS=true`
(default `false`).

## How hooks show up in the UI

The generic form derives its lifecycle buttons from document state, not
from your module code: a submittable entity (`submittable: true` in the
entity definition) offers **Submit** on drafts, **Cancel** on submitted
documents and **Amend** on cancelled ones, and the engine runs your
`before_submit`/`on_submit` (or `before_cancel`/`on_cancel`) hooks inside
those transitions. Postings belong in `on_submit`; reversals in
`on_cancel`. Fields your users may still edit after submit carry
`allow_on_submit: true`; everything else renders read-only once
submitted.

Workflow transitions whose target state moves `docstatus` run the same
submit/cancel hooks, and the form lists every transition the caller may
take from the current state — no frontend code needed. Transitions run immediately (only ones needing a comment
open a dialog); buttons beyond the lifecycle (module-contributed actions)
are a separate planned extension point (ticket #273).

While an entity has a workflow, the plain `submit` is refused and the form
does not show it: the workflow's transitions submit instead. The plain
`cancel` is refused too if the workflow has a cancelled state. A hook or a
write of your own cannot change `docstatus` or `workflow_state` either. If
your module posts a document it derived from an approved one, see
[`skip_workflow`](../authoring/sdk.md#documents-under-an-approval-workflow).
