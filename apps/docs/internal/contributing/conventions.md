---
title: Conventions and adding a module
sidebar_position: 4
---

Shared rules live in [`skills/`](/root/skills/CLEAN_CODE):

- [`CLEAN_CODE.md`](/root/skills/CLEAN_CODE): language-agnostic rules and ERP invariants
- [`FASTAPI.md`](/root/skills/FASTAPI): Python via uv, pytest
- [`POSTGRES.md`](/root/skills/POSTGRES): schema, tenant keys, ledgers, pgTAP
- [`REACT.md`](/root/skills/REACT): TypeScript and pnpm, Vitest
- [`FRONTEND_TESTING.md`](/root/skills/FRONTEND_TESTING): Vitest unit tests and Playwright E2E
- [`MCP.md`](/root/skills/MCP): the MCP server for AI agents

Plus the rules that apply to every change:

- **Database:** migrations are **forward-only** — never edit an applied file;
  add a new numbered file instead and follow expand/contract (new shape first,
  old shape removed one release later). Never add row-level security or
  policies: scope every query by `tenant_id` ([tenant isolation](../tenant-isolation.md)),
  give tenant references composite `(tenant_id, x)` keys, and add no roles or grants: one application role owns the database, and which component reaches which tables is declared in `erp_core.data.components` ([component access](../tenant-isolation.md#component-access)). Never
  run `erp db reset` against a database you share with others, and never stop
  or reset the shared local Postgres instance. Details: [migrations runbook](../runbooks/migrations.md).
- **Checksums:** module migrations are recorded with SHA-256 in
  `meta.module_migrations`; a changed file fails the install with
  `MigrationChecksumError` instead of silently diverging.
- **UI:** use theme tokens, never hard-coded colors or radii. Icons are
  `lucide-react` only (named imports, Tailwind-sized, `aria-hidden` when
  decorative); never inline SVG, other icon packages, or emoji/Unicode glyphs
  as icons.
- Every new behavior gets tests. Never weaken, skip, or delete a test to make
  it pass.

## Adding a shadcn/ui primitive

`packages/ui` owns the shadcn/ui primitives (Tailwind 3.4, `components.json`
style `new-york`). To add one, run a 2.x CLI that still supports v3 and
export the result from the package index:

```bash
cd packages/ui && pnpm dlx shadcn@2.3.0 add button
```

Import Radix from the unified `radix-ui` package (never add
`@radix-ui/react-*` packages). Keep edits to generated primitives minimal
and documented with a comment at the top of the file, so upgrades stay
possible. Build ERP components (`StatusBadge`, `LinkCombobox`,
`ConfirmDialog`) on top of primitives, never beside them. Full rules:
[`REACT.md`](/root/skills/REACT).

## Icons

`lucide-react` is the only icon set. Module metadata and navigation name
icons by their Lucide name (`icon: "Gift"` in `module.yaml`, or in
`GET /api/v1/meta/navigation` entries — PascalCase like `ShoppingCart`;
kebab-case like `shopping-cart` also resolves). The shared `Icon`
component in `@justerp/ui` turns such a name into a component:

```tsx
import { Icon } from "@justerp/ui";
<Icon name="Gift" className="size-4" />;
```

- Icons that come from data (navigation entries, command palette results,
  anything carried by metadata) render through `Icon`. Static icons chosen
  in code keep direct `lucide-react` named imports — that tree-shakes
  better; do not rewrite working code just to route it through `Icon`.
- `Icon` is decorative by default (`aria-hidden`); pass `aria-label` or
  `title` to make it meaningful (`role="img"` with that label).
- Unknown, empty or non-string names render a neutral fallback icon and
  warn once in development — they never throw and never render nothing.
- Bundle size is the constraint: `Icon` resolves through a static registry
  of named imports, never the whole Lucide set. A module that needs more
  icons calls `registerIcons` from `@justerp/ui` in its frontend entrypoint
  (next to `defineFrontendModule`), keyed the same way:

```ts
import { registerIcons } from "@justerp/ui";
import { Tractor } from "lucide-react";

registerIcons({ Tractor });
```

A module in this repository adds its icons to the registry itself
(`packages/ui/src/components/icon.tsx`): `tools/ci/check_navigation_icons.py`
refuses a name that the kernel, a `module.yaml` or a frontend names and the
registry lacks. After changing a module's menu run it with `--write`; it
rewrites `apps/web/e2e-built/navigation.json`, the menu that the browser test
of the built app opens.

## Development builds

Code in `packages/*` and `modules/*/frontend` asks `isDevBuild()` from
`@justerp/engine`, never `import.meta.env`, which ESLint refuses there. A
production app loads those packages as shared modules built by esbuild, where
`import.meta.env` is undefined and reading `.DEV` throws. The dev server and
Vitest define it, so only a built app shows the difference.

## Adding a module

A module is a folder in `modules/` with a `module.yaml` manifest, its entities and
tables as Python classes in `src/<package>/definitions/` ([guide](/authoring/entities)), views and
permissions as YAML in `metadata/`, SQL `migrations/`, optional Python (controllers, hooks,
routes, jobs), and an optional frontend package. Follow
[`ARCHITECTURE.md` §9](/root/ARCHITECTURE#9-module-system) for the layout and
§25 for the end-to-end worked example (a `quality` module extending
`inventory` without touching it); use the [modules runbook](../runbooks/modules.md)
for install/upgrade operations and the [migrations runbook](../runbooks/migrations.md)
for the migration rules. There is no `erp module new` scaffolding in this
repo's CLI yet (planned under §9.10); copy a small module such as `modules/webhooks/` as the starting
point and validate with:

```bash
uv run erp modules install <name>
uv run erp tenant enable demo <name>
uv run erp metadata compile --check
```
