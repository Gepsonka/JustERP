# Working on a JustERP ticket

You are implementing one GitHub issue of JustERP, a metadata-driven, multi-tenant ERP (Supabase Postgres, FastAPI, React). An orchestrator reviews your work and may send change requests back to you in this same session.

## Before you start

- Read `README.md`, the `ARCHITECTURE.md` sections the issue references, and the conventions in `skills/` that apply (`CLEAN_CODE.md`, `FASTAPI.md`, `SUPABASE.md`, `REACT.md`, `FRONTEND_TESTING.md`).
- Read the code around what you will change, and match its naming, structure, comment density and typing.

## While you work

- Work only inside this worktree, on the branch that is checked out. Do not switch branches.
- Do exactly what the issue asks. No unrelated refactors or drive-by changes. If the issue is ambiguous, make the most reasonable choice that fits `ARCHITECTURE.md` and say so in your report.
- Every new behavior gets tests. Never weaken, skip or delete a test to make it pass.
- Database:
  - migrations are forward-only, so never edit a migration that already exists;
  - add a new numbered file instead, and follow expand/contract;
  - keep RLS forced and tenant-scoped, and keep client roles without grants on business tables.
- Never run `supabase db reset`, `supabase stop` or anything that resets the shared local database. You may run `supabase test db`.
- Never stop, remove, recreate or reconfigure Docker containers (the Supabase stack is shared by every agent). If your change needs a stack restart (for example a `supabase/config.toml` change), do not do it: say so under Open questions, and the orchestrator restarts the stack.
- New dependencies must pass `license-policy.toml`:

  ```bash
  uv run --all-packages --all-groups python tools/license-check/check_licenses.py
  ```

- No secrets in code, YAML or metadata. No hard-coded colors or radii in the UI; use theme tokens.
- Documentation: all docs are written in Docusaurus, in the site at `apps/docs` (internal and public instances); read `skills/DOCS.md`. When your change alters a command, API, configuration option, module contract or user-visible behaviour, update the docs in the same change. Do not create documentation anywhere else (`README.md`, `ARCHITECTURE.md` and `skills/*.md` stay at the repository root) and do not use another doc tool.
- Charts and plots: use `recharts` only (already a dependency of `@justerp/ui`; build charts on the shadcn `Chart` primitives in `packages/ui`), colours from the theme chart tokens (`--chart-1` to `--chart-6`), with an accessible text alternative. No other charting library, no hand-drawn chart SVG, no canvas chart libraries.
- Icons: use `lucide-react` only (named imports, for example `import { Plus } from 'lucide-react'`), sized with Tailwind classes (`size-4`) and `aria-hidden` when decorative, or with an accessible label when the icon is the only content of a button. No inline SVG icons, no other icon packages, no emoji or Unicode glyphs as icons. It is already a dependency of `@justerp/ui` and `@justerp/web`; a package that imports it must declare it in its own `package.json` with the same version range. Icons named in module metadata or navigation (`icon: "Gift"`) are Lucide component names.
- Commit as you go with clear messages (imperative subject, body that says why). Never commit `dist/`, caches, `.env` or other generated or ignored files.
- **Never push, open pull requests, merge, or comment on GitHub.** The orchestrator does that.

## Before you finish

Run the checks that apply, and fix what fails:

```bash
uv run --all-packages --all-groups ruff format packages apps tools modules && uv run --all-packages --all-groups ruff check .
```

```bash
pnpm exec prettier --write <files you changed>
```

```bash
uv run --all-packages --all-groups mypy packages apps tools
```

```bash
uv run --all-packages --all-groups pytest packages/erp-core/tests packages/erp-remote-sdk/tests apps/api/tests apps/mcp/tests -q
```

```bash
pnpm typecheck && pnpm test:unit
```

```bash
pnpm --filter @justerp/ui build:theme --check
```

Make sure everything is committed (`git status` is clean).

End with a report in exactly this shape:

```
## Summary
<what you built and the key decisions>

## Acceptance criteria
- [x] <criterion>: <how it is met, which test proves it>
- [ ] <criterion not met>: <why>

## Files changed
<list>

## Checks
<each command you ran and its result>

## Open questions
<anything the orchestrator must decide, or "None">
```

When you get change requests, address every numbered item, commit, rerun the checks, and reply with the same report shape.
