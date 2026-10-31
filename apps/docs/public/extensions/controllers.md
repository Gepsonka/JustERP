---
title: Controller mixins
sidebar_position: 2
---

Each entity has exactly one owning controller class. Other modules change
its behavior with mixins instead of editing the owner's source: a mixin
overrides a method and chains with `super()`, and the engine composes one
concrete controller per entity at startup in module dependency order.

## Register from `Module.register`

The production path is `ctx.controllers` inside your module's `register`
method:

```python
# erp_discounts/__init__.py
from erp_core.modules import Module
from erp_discounts.controllers import sales_order


class DiscountsModule(Module):
    name = "discounts"

    def register(self, ctx):
        ctx.controllers.register_mixin("sales.SalesOrder", sales_order.SalesOrderDiscount)
```

```python
# erp_discounts/controllers/sales_order.py
class SalesOrderDiscount:
    def compute_totals(self):
        super().compute_totals()
        if self.doc.custom.get("discount_pct"):
            self.doc.grand_total *= 1 - self.doc.custom["discount_pct"] / 100
```

The owning module registers its class the same way with
`ctx.controllers.register_owner`. Your module must list the owner in
`depends:` in `module.yaml` — otherwise startup fails with a dependency
error naming your mixin.

Use **hooks** ([Lifecycle hooks](lifecycle-hooks.md)) to add behavior at
a lifecycle point; use **mixins** to change how an existing method works
(override a calculation, alter defaults).

## The global decorators are not the production path

`@controller` / `@extends` register into a global registry used by tests
and examples — they do **not** reach the engine on their own. A module
that decorates a class but never calls `ctx.controllers` installs fine
and the mixin silently never runs.

Like [hooks](lifecycle-hooks.md), the engine reports this at startup:
when the registries freeze, every globally decorated class that never
reached the engine is logged once at `WARNING` with its qualified name
and module, telling you to register it from `Module.register`. Set
`STRICT_GLOBAL_DECORATORS=true` (default `false`) to fail startup
instead of warning.
