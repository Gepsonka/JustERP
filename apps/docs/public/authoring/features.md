---
title: "Using other modules' features"
sidebar_position: 3
---

# Using other modules' features

A hard dependency (`depends`) means your module cannot work without the
other module: the build adds it, or fails. A **feature dependency** means
your module works without it, but some functionality does not — the
platform detects this and degrades instead of failing
(`ARCHITECTURE.md` §9.12). Prefer a feature dependency whenever your
module is still useful without the other module's capability.

## Provide a feature

Declare what your module offers in `module.yaml`:

```yaml
provides:
  features: [post.send, post.tracking]
```

A feature id is `<owner>.<capability>` (lowercase, dots, underscores;
the kernel's own flags like `comments` are single-segment). Every id has
exactly one provider: two modules claiming the same id fail the build
with both names, so fix the manifests instead of relying on load order.

Then offer a callable from `Module.register` — it runs when another
module calls your feature:

```python
class CourierModule(Module):
    name = "courier"

    def register(self, ctx: RegistrationContext) -> None:
        ctx.features.provide("post.send", send_letter)
```

`send_letter` can be sync or async and receives whatever the caller
passes. Omit it for availability-only flags (a view renderer, a badge):
callers gate on availability and `call` returns `None`.

When your feature needs deployment configuration, say so in the
manifest — the feature reports itself unavailable until it is set:

```yaml
available_when:
  - config: POST_API_KEY
  - setting: post_enabled
```

`config` names a non-empty environment variable; `setting` names a truthy
tenant setting. For richer checks, pass `check=` to `provide` — a sync or
async callable receiving the tenant id.

System-backed features degrade the same way. When your feature
needs a Python package that itself needs a system library (for example
WeasyPrint, which dlopens Pango at import), declare it so a machine
without the library degrades instead of failing:

```yaml
available_when:
  - python_import: weasyprint # a real import must succeed
  # - system_library: pango-1.0  # or check the shared library directly
```

`python_import` does a real import (`find_spec` is not enough: binding
packages raise at import when their system library is missing);
`system_library` names a shared library checked via
`ctypes.util.find_library`. The kernel's reason stays generic (which
package or library is missing); return a reason string from your
`provide(..., check=...)` probe for the module-specific hint (which
library, and the fix). Callers gating on `available()` / `status()` see
that reason instead of a generic failure.
Pair this with `system_dependencies` in the same `module.yaml` so `erp build`
installs the Debian packages for selected modules only (see
[Choosing a distribution](../deployment/choosing-modules.md)).

`python_import` is a post-install check at runtime, not a precondition:
the Platform API install job installs a module's Python requirements
first and only refuses afterwards when the import still fails (which
means a system library is missing). Never gate a pure-Python
requirement behind `python_import` to block the install — the install is
what provides it.

## Use a feature

Declare what you would like to use, with the fallback contract that
applies when the provider is absent:

```yaml
uses:
  - feature: post.send
    fallback: skip
    reason: Order confirmations
```

`fallback` is `skip` (return a typed skip, never raise), `log` (the same
plus a once-per-process warning), or `error` (raise `FeatureUnavailable`,
because that code path cannot work without the feature). A `uses` entry
for a feature nobody in the build provides is allowed — that is the
point — so `erp modules check` and `erp build` only _report_ it
(`--strict-features` turns any unmet `uses` into an error).

Call it from hooks, routers, jobs and workers through the context
facade, which never raises for an absent provider:

```python
result = await ctx.features.call("post.send", order.email, body)
if is_skipped(result):
    logger.info("order %s confirmed without letter (%s)", order.id, result.reason)
```

`call` honors your manifest's fallback unless you pass
`fallback=` explicitly; provider bugs still propagate as real errors.
Services follow the same rule: `ctx.services.optional("courier.rates")`
returns `None` when no provider exists.

## Gate the UI

The shell fetches `GET /api/v1/meta/features` once per session and gates
optional controls on the verdicts. Gate a button or panel with the hook
and the component:

```tsx
import { IfFeature, useFeature } from "@justerp/engine";

const { available } = useFeature("post.send");

return (
  <IfFeature id="post.send">
    <Button type="button" onClick={sendLetter}>
      Send letter
    </Button>
  </IfFeature>
);
```

While the verdicts load (or the endpoint errors) the control stays
hidden — never flashed broken. Feature-gated routes, actions and
navigation entries take a `feature:` field instead and disappear from
the registry while their feature is off:

```ts
defineFrontendModule({
  name: "shop",
  actions: [
    {
      entity: "shop.Order",
      label: "Send letter",
      placement: "form.menu",
      run: sendLetter,
      feature: "post.send",
    },
  ],
});
```

## Check the degradation report

Before shipping, run the report to see every unmet `uses`, what its
fallback does, and which module would provide it:

```bash
erp modules check
erp modules check --modules shop --strict-features
```

Test your module twice — with and without each optional provider —
so both paths stay green. The Apps catalog shows the same report per
module ("works without X, feature Y off"), computed from the manifests.

## Example: stock balances (`inventory.stock`)

The inventory module offers its balances two ways behind one id
(`ARCHITECTURE.md` §20): gate on the feature, call the service.
Declare the dependency with the skip fallback so your module installs
without inventory:

```yaml
provides:
  features: [sales.stock_check]
uses:
  - feature: inventory.stock
    fallback: skip
    reason: Available-to-promise needs on-hand quantities
```

Read balances through the service — never the balance table — so your
numbers always agree with the app's:

```python
svc = ctx.services.optional("inventory.stock")
if svc is None:  # inventory absent: degrade (skip the check, hide the badge)
    ...
on_hand = await svc.get_balance(connection, tenant_id, item_id)
need = await svc.available(connection, tenant_id, item_id, warehouse_id)
```

`get_balance` sums the Bin cache across warehouses (or one warehouse
when named); unknown combinations read as zero. `available` equals on
hand until reservations land — the call shape already carries the
warehouse, so no caller changes when they do. Users of the HTTP API
take the same numbers from `GET /api/v1/inventory/stock?item=&warehouse=`
(see the [API reference](../api-reference/paths.md)).
