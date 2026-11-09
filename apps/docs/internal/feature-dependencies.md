---
title: "Feature dependencies"
---

# Feature dependencies

How modules depend on each other without hard coupling
(`ARCHITECTURE.md` §9.12, issue #217). The [authoring
guide](/authoring/features) is the module-author view; this
page is the platform view: where each piece lives and why it behaves the
way it does.

## Manifests are the contract

`provides.features`, `uses` and `available_when` live in `module.yaml`
(`schemas/module.schema.json`, parsed by
`erp_core.modules.manifest`). Feature ids allow single-segment kernel
flags (`comments`) but module features are `<owner>.<capability>`.
`uses` of a feature nobody in the build provides is allowed — that is
the point of the mechanism — so validation rejects malformed ids,
unknown fallbacks and duplicate claims, never unknown providers.

`available_when` entries are `{config: NAME}` (non-empty environment
variable), `{setting: NAME}` (truthy tenant setting),
`{python_import: MODULE}` (a real import succeeds — `find_spec` is not
enough, since binding packages raise at import when their system library
is missing) and `{system_library: LIB}` (resolves via
`ctypes.util.find_library`). Kernel reasons stay generic (no module
knowledge): the module's Python probe adds the precise hint by returning
a reason string.

`resolve_feature_providers` maps every id to its single owner and raises
`DuplicateFeatureError` naming both modules. It runs in `register_modules`
(before any code), in `resolve_distribution` (so `erp build` fails), and
inside `build_degradation` (so the report never hides a conflict).

## One registry, kernel included

`FeatureRegistry` (`erp_core.modules.features`) holds every provider:
manifest-declared entries first, then each `Module.register` merges its
callable and Python probe via `ctx.features.provide` (same-module merges,
cross-module duplicates fail). The kernel registers its own flags
(`attachments.upload` gated on `S3_ENDPOINT_URL`, `views.kanban`,
`views.calendar`, `comments`, `themes`) from `erp_core.kernel.features.register_kernel_features`
through the same registry — the kernel is not a module and never names one.

## Availability is computed per tenant

A feature is available when its provider is in the build, enabled for
the tenant (`core` always is), and every `available_when` check plus the
Python probe passes. `resolve_feature_status` computes this;
`FeaturesView` (`ctx.features`) is the tenant-scoped facade on request
(`EngineTransaction`), hook (`RequestHookContext`), controller
(request-bound) and worker (`HandlerContext`) contexts:

- `available(id)` → bool, never raises;
- `call(id, ..., fallback=...)` → the provider's return, or a typed
  `FeatureSkipped` for `skip`/`log` (`log` warns once per process), or
  `FeatureUnavailable` (a `DomainError`, mapped to 503
  `feature_unavailable` problem+json) for `error`. The fallback defaults
  to the calling module's `uses` entry, then `skip`. Provider bugs
  propagate — only absence degrades. A probe may return a reason string
  instead of a bare boolean: that string becomes the status reason, so
  modules name the missing library and the fix (the printing probe
  returns WeasyPrint's Pango message; the kernel itself never does).
- `ctx.services.optional(name)` (backed by `ServiceRegistry.optional`)
  returns `None` for an absent provider, even before the registry
  freezes.

Verdicts cache per process and tenant. `invalidate_feature_cache`
refreshes them: the modules API calls it on enable/disable, and the
compiled-metadata `NOTIFY` path calls it alongside the metadata evict,
so configuration changes refresh verdicts too. Views built with an
explicit `enabled` set skip the cache (tests stay deterministic).

## Static reporting

`build_degradation(selected, catalog=...)` lists every `uses` with no
provider in the resolved set, with the fallback and the catalog modules
that would provide it. `erp modules check` and `erp build` print it via
`format_degradation`; `--strict-features` fails on any unmet `uses`.
The modules catalog and detail endpoints expose the same entries
(read-only `unmet_uses`, plus `provides_features`/`uses`) so the Apps
catalog renders "works without X, feature Y off".

## Frontend gating

`GET /api/v1/meta/features` serves every known feature with its
per-tenant verdict (ETag over tenant + verdicts, any member may read).
The shell writes the available ids into the zustand feature store and
the registry's feature filter: `useFeature(id)` / `<IfFeature id>`
hide dependent controls while loading or on error (never flashed
broken), and feature-gated routes, actions and navigation entries
disappear from the registry. Slot contributions need no feature filter:
they already come only from modules present in the build and enabled
for the tenant.

## Testing

`packages/erp-core/tests/test_module_features.py` runs neutral scratch
modules (courier/shop/ledger — never a business module) with and
without the provider: `skip`/`log`/`error` fallbacks, enablement and
config-gated availability, cache invalidation, and the report.
`apps/api/tests/test_features.py` covers the endpoint (including the
disabled→enabled flip and ETag), the catalog fields, the 503 mapping
and hook-context access. `apps/web/src/engine/features.test.tsx`
covers the hook, the component and registry gating; `e2e/features.spec.ts`
hides and re-shows the Kanban button with mocked verdicts.
