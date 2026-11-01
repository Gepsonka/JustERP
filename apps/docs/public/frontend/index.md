---
title: "Frontend modules"
sidebar_position: 6
---

# Frontend modules

The `@justerp/engine` API for module UI: `defineFrontendModule`, the
registry, slots, and the build wiring. Metadata views already render
standard CRUD from YAML — write a frontend module only for custom
widgets, injected panels, extra pages, or row actions.

Covered by `packages/engine-web/tests/registry.test.tsx` (registration,
duplicates, unknown slots) and `apps/web/src/modules/index.test.ts`
(generated index freshness).

## `defineFrontendModule`

`packages/engine-web/src/define-module.ts`. The function is a typed
pass-through — it validates nothing itself; the `FrontendRegistry`
validates on registration. A module definition:

```ts
import { defineFrontendModule } from "@justerp/engine";

export default defineFrontendModule({
  name: "quality",
  // Custom editor for one field (key is always Entity.field):
  widgets: {
    "QualityCheck.result": ({ value, onChange, readOnly, disabled, error }) => null,
  },
  // Components injected into named regions of any module's views:
  slots: {
    "QualityCheck.form.header": () => null,
  },
  // Extra pages:
  routes: [
    { path: "/quality/board", component: () => null, permission: "quality.QualityCheck.read" },
  ],
  // Row and toolbar buttons:
  actions: [
    {
      entity: "QualityCheck",
      label: "Escalate",
      placement: "row",
      visible: (doc, user) => doc.result === "fail",
      run: async (doc, api) => {
        api.notify("Escalated to the quality manager");
      },
    },
  ],
  // Navigation entries (merged with the manifest navigation):
  navigation: [{ section: "Operations", label: "Quality board", path: "/quality/board" }],
});
```

Field reference: `WidgetProps` is `{ def, value, onChange, readOnly?,
disabled?, error? }`; `SlotProps` is `{ doc?, meta?, ... }`; actions
receive the document and a `FrontendActionApi` with exactly two methods,
`openDialog` and `notify` — there is no generic REST helper and no
toasts. Navigation icons are Lucide component names rendered with
`aria-hidden`; an icon-only button needs an accessible label.

## Slot names

Slots address another module's views without touching its code. The
standard regions (`packages/engine-web/src/registry.ts`,
`STANDARD_SLOT_NAMES`):

- `{Entity}.form.header`, `{Entity}.form.sidebar`,
  `{Entity}.form.footer`, `{Entity}.form.tab:{tabId}`
- `{Entity}.list.toolbar`, `{Entity}.list.row_actions`
- `app.dashboard.widgets`, `app.navbar.right`

A contribution keyed by the `{entity}.*` template (for example
`{entity}.list.toolbar`) serves every entity's matching region without
enumerating entities the module must not know — the import/export list
buttons work this way. Exact entity keys still win and render first.

Use `useSlotComponents(slot, props)` to render a region and `useWidget(entity,
field)` to resolve an override. Read regions with `<Slot name={...} />`
in custom pages so other modules can inject into yours.

## Registry and enablement

`FrontendRegistry` owns every installed frontend module: names must be
unique and match `module.yaml`, widget keys must be `Entity.field`,
slots must use known regions, routes need a leading `/`. Violations
throw at startup — misconfigurations fail the build, not the click.
`setEnabledModules` filters the registry per tenant, so disabled
modules contribute no routes, slots or navigation.

## Build wiring

The web app does not import frontend modules by hand.
`apps/web/scripts/generate-modules.ts` scans
`modules/*/frontend/package.json`, orders modules by each manifest's
`depends`, and writes `apps/web/src/modules/index.ts`. After adding,
removing or renaming a frontend package:

```bash
pnpm --filter @justerp/web build:modules
pnpm --filter @justerp/web build:modules --check
```

The `--check` variant is a CI gate (`index.test.ts` fails when the
committed file is stale) — always commit the regenerated index. The
package itself needs `main`/`types`/`exports` pointing at the module
entry (`./src/index.ts`) and a `private: true` marker; see
`modules/core/frontend/package.json`. Theming comes from chart tokens
(`--chart-1` … `--chart-6`) and UI primitives from `@justerp/ui` —
never hard-code colors, radii or raw SVGs in module UI.
