---
title: Conventions and adding a module
sidebar_position: 4
---

Shared rules live in [`skills/`](/root/skills/CLEAN_CODE):

- [`CLEAN_CODE.md`](/root/skills/CLEAN_CODE): language-agnostic rules and ERP invariants
- [`FASTAPI.md`](/root/skills/FASTAPI): Python via uv, pytest
- [`SUPABASE.md`](/root/skills/SUPABASE): schema, RLS, ledgers, pgTAP
- [`REACT.md`](/root/skills/REACT): TypeScript and pnpm, Vitest
- [`FRONTEND_TESTING.md`](/root/skills/FRONTEND_TESTING): Vitest unit tests and Playwright E2E
- [`MCP.md`](/root/skills/MCP): the MCP server for AI agents

Plus the rules that apply to every change:

- **Database:** migrations are **forward-only** — never edit an applied file;
  add a new numbered file instead and follow expand/contract (new shape first,
  old shape removed one release later). Keep RLS forced and tenant-scoped, and
  keep the `anon`/`authenticated` roles without grants on business tables. Never
  run `supabase db reset`, `supabase stop`, or anything that resets the shared
  local database. Details: [migrations runbook](../runbooks/migrations.md).
- **Checksums:** module migrations are recorded with SHA-256 in
  `meta.module_migrations`; a changed file fails the install with
  `MigrationChecksumError` instead of silently diverging.
- **UI:** use theme tokens, never hard-coded colors or radii. Icons are
  `lucide-react` only (named imports, Tailwind-sized, `aria-hidden` when
  decorative); never inline SVG, other icon packages, or emoji/Unicode glyphs
  as icons.
- Every new behavior gets tests. Never weaken, skip, or delete a test to make
  it pass.

## Adding a module

A module is a folder in `modules/` with a `module.yaml` manifest, entity/view
YAML in `metadata/`, SQL `migrations/`, optional Python (controllers, hooks,
routes, jobs), and an optional frontend package. Follow
[`ARCHITECTURE.md` §9](/root/ARCHITECTURE#9-module-system) for the layout and
§25 for the end-to-end worked example (a `quality` module extending
`inventory` without touching it); use the [modules runbook](../runbooks/modules.md)
for install/upgrade operations and the [migrations runbook](../runbooks/migrations.md)
for the migration rules. There is no `erp module new` scaffolding in this
repo's CLI yet (planned under §9.10); copy `modules/core/` as the starting
point and validate with:

```bash
uv run erp modules install <name>
uv run erp tenant enable demo <name>
uv run erp metadata compile --check
```
