# Working on a JustERP ticket

You are implementing one GitHub issue of JustERP, a metadata-driven, multi-tenant ERP (plain Postgres 17, FastAPI, React). An orchestrator reviews your work and may send change requests back to you in this same session.

## Before you start

- Read `README.md`, the `ARCHITECTURE.md` sections the issue references, and the conventions in `skills/` that apply (`CLEAN_CODE.md`, `FASTAPI.md`, `POSTGRES.md`, `REACT.md`, `FRONTEND_TESTING.md`).
- Read the code around what you will change, and match its naming, structure, comment density and typing.

## While you work

- **Kernel versus modules (maintainer directive, `ARCHITECTURE.md` §9.11 to §9.13).** `core` is not a module: it is the kernel (sign-in, tenancy, users and invitations, permissions, metadata engine, themes, settings, audit, comments, attachments, view renderers, the module system, jobs, API conventions). Everything else is an optional module in `modules/<name>/` with its own manifest, migrations (never platform migrations), routes, jobs, entities and frontend package; the kernel never imports or names a module. A module that uses another module's functionality declares it as a feature (`provides.features`, `uses`) and degrades when it is absent (`ctx.features`), it does not hard-depend on it unless it truly cannot work without it. If the ticket does not tell you whether something is kernel or module, ask under Open questions instead of adding it to the platform packages.
- **Two ways to run it (maintainer directive, `ARCHITECTURE.md` §9.15).** The same code is self-hosted (easy: a few commands, one tenant, no outside accounts or services, optional services such as S3 and SMTP degrade through features) and run by the maintainer as a hosted multi-tenant service (runtime module installation, tenant lifecycle, quotas). Never assume a single tenant, a build-time-only module set or a particular host; keep per-tenant state tenant-scoped; make module install and upgrade re-runnable and additive-first (expand, then contract) because replicas roll one by one; hosted-only concerns (sign-up, plans, billing) are optional modules, never kernel code; in-process modules are first-party or vetted only, customer and third-party code is a remote module.
- Use only the services in your `.stack.env` (your database, the S3/RustFS endpoint `S3_ENDPOINT_URL` and your bucket, Auth, API). Other Docker containers and ports on this machine belong to other projects (for example a MinIO on `127.0.0.1:9000`): never connect to, probe, list or test against them, and never run a test against a port that is not in your `.stack.env`. If something you need is missing from `.stack.env`, say so under Open questions instead.
- **Housekeeping (disk space and system load).** Leave nothing behind: drop the scratch databases you create, stop the dev servers and background processes you start, and remove any temporary Docker container or volume you created yourself for this ticket (names carrying your ticket id) together with its volumes. Your private stack (`justerp-b<your issue>`) belongs to the orchestrator and is removed with its volumes when the ticket is done; unused JustERP containers, volumes and networks of finished tickets are pruned regularly (`scripts/prune-docker.sh`). Never remove another ticket's stack, the shared dev stack or any container that is not yours, and never run `docker system prune` or `docker volume prune`.
- Playwright: run the e2e suite with your own port (`PLAYWRIGHT_PORT=<5200 + issue % 700> pnpm exec playwright test`), never on the default 5173, which other checkouts use.
- The ticket's `serve.sh` API and the live Playwright project's API bind the same internal port (`ENGINE_INTERNAL_PORT`): stop the first before you run the second, or it refuses to start.
- **Context budget.** Your context window is limited, and a provider error (HTTP 400, "invalid parameters") means it overflowed and the session is lost. A tool result stays in the context for the rest of the session. So never read a large file whole: `ARCHITECTURE.md` is about 100 KB and every file in `skills/` about 20 KB. Find the section first (`grep -n '^## ' ARCHITECTURE.md`), then read only that range (`offset`/`limit` or `sed -n 'A,Bp'`), and read only the `skills/` files the ticket needs, in ranges. Do not read many large files in one parallel batch; prefer `grep -n` and short ranges to whole files; cap command output with `| head`. Commit after every coherent step (a work-in-progress commit is fine) so that nothing is lost if the session dies.
- Work only inside this worktree, on the branch that is checked out. Do not switch branches.
- Do exactly what the issue asks. No unrelated refactors or drive-by changes. If the issue is ambiguous, make the most reasonable choice that fits `ARCHITECTURE.md` and say so in your report.
- Every new behavior gets tests. Never weaken, skip or delete a test to make it pass.
- Database:
  - migrations are forward-only, so never edit a migration that already exists;
  - add a new numbered file instead, and follow expand/contract;
  - Postgres is plain storage (epic #364): add no RLS, policies, triggers or SQL functions; scope every query by `tenant_id` through `tx.connection` (the tenant SQL guard and `tools/ci/check_tenant_sql.py` must pass), and keep client roles without grants on business tables.
- Your branch has its own private stack, started by the orchestrator: its own database `justerp_issue_<n>` in the one local Postgres instance (`justerp-pg` on `127.0.0.1:55432`, plain Postgres 17 plus pgTAP), its own auth sidecar and its own S3 bucket, with the branch's migrations applied and all modules installed. Its settings are in `.stack.env` at the root of your worktree (the brief says how to load them). Use it for everything that touches a database: pytest, the API, the web app, migrations, pgTAP. After you add a migration:

  ```bash
  set -a; . ./.stack.env; set +a
  uv run --all-packages --all-groups erp db migrate
  uv run --all-packages --all-groups erp db test
  uv run --all-packages --all-groups erp modules install --all
  ```

  Never use another database of the instance (`justerp_dev`, other tickets' `justerp_issue_*`, reviews' `justerp_review_*`): other tickets and the orchestrator work in them, and their fixed-name scratch tables and migrations will collide with yours. Your database is yours: you may recreate it (`uv run --all-packages --all-groups erp db reset --yes`, then `erp modules install --all`), but never stop, restart or reset the instance, never drop a database that is not yours or the sign-in service's role (`erp_auth` is shared by every database), and never touch other Docker containers. Scratch databases you create yourself carry your issue number (`justerp_issue_<n>_scratch`) and are dropped when you are done, together with the identity database `erp db migrate` creates next to each one (`<name>_identity`). If you have no `.stack.env`, create a scratch database as described in the ticket notes and say so in your report.
- If your change needs a change to the stack itself (for example the sidecar's environment or `db/Dockerfile`), say so under Open questions: the orchestrator restarts the stack.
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
